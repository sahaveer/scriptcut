"""
Companion Screen Recording Sync & Mirror Cut Assembler.

Applies the exact keep/cut timeline decisions made on the primary camera footage
(including pacing-profile cut geometry, transcript word/silence deletions, zoom
edges, and reordered blocks) to a paired companion screen recording.

Design invariants:
- Original source media is strictly read-only.
- Master piece durations are locked to camera's `align_to_frames` grid so
  camera and screen exports share exact frame boundaries and zero cumulative drift.
- VFR / sparse-keyframe desktop screen captures (OBS, ShareX, Game Bar, etc.)
  are sliced via `-noaccurate_seek -copyts` + `tpad=stop=-1:stop_mode=clone` + `fps`
  so held static UI frames are never dropped or shifted.
- Cumulative rounding deadlines guarantee <= 0.5 frame total discrepancy across
  arbitrary numbers of cuts even when matching different framerates (e.g. 29.97 vs 60).
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from scriptcut.engine import encoders
from scriptcut.engine.audio_mastering import FFMPEG_BIN
from scriptcut.engine.video_assembler import align_to_frames

FFPROBE_BIN = "ffprobe"
FADE_SEC = 0.003  # 3 ms anti-click micro-fade matching video_assembler.py
_PROBE_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}


def _probe_bin() -> str:
    return FFPROBE_BIN if Path(FFPROBE_BIN).is_file() else "ffprobe"


def _parse_rate(rate_str: Any) -> float:
    if not rate_str:
        return 0.0
    s = str(rate_str).strip()
    if not s or s == "0/0":
        return 0.0
    try:
        if "/" in s:
            num, den = s.split("/", 1)
            d = float(den)
            if d <= 0:
                return 0.0
            return float(num) / d
        return float(s)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _canonical_rate(rate_str: Any, fallback_fps: float = 30.0) -> Tuple[float, str]:
    """Return clean (float_fps, ffmpeg_rate_str) preserving exact NTSC fractions."""
    raw_s = str(rate_str or "").strip()
    val = _parse_rate(raw_s)
    if not (0.5 <= val <= 240.0):
        val = float(fallback_fps) if (0.5 <= fallback_fps <= 240.0) else 30.0
        raw_s = ""

    # Preserve standard exact NTSC rational strings where matched
    if raw_s == "30000/1001" or abs(val - 30000.0 / 1001.0) < 0.005:
        return 30000.0 / 1001.0, "30000/1001"
    if raw_s == "60000/1001" or abs(val - 60000.0 / 1001.0) < 0.01:
        return 60000.0 / 1001.0, "60000/1001"
    if raw_s == "24000/1001" or abs(val - 24000.0 / 1001.0) < 0.005:
        return 24000.0 / 1001.0, "24000/1001"

    if abs(val - round(val)) < 1e-3:
        iv = int(round(val))
        return float(iv), f"{iv}/1"

    if "/" in raw_s:
        try:
            frac = Fraction(raw_s)
            if frac.denominator > 0 and 0.5 <= float(frac) <= 240.0:
                return float(frac), f"{frac.numerator}/{frac.denominator}"
        except (ValueError, ZeroDivisionError):
            pass

    rounded = round(val, 3)
    return rounded, f"{rounded:.3f}"


def probe_media_specs(path: str | Path, use_cache: bool = True) -> Dict[str, Any]:
    """Probe video & audio stream properties, including VFR screen recording detection."""
    p = Path(path)
    cache_key: Optional[Tuple[str, int, int]] = None
    if use_cache and p.is_file():
        try:
            st = p.stat()
            cache_key = (str(p.resolve()), int(st.st_mtime_ns), int(st.st_size))
            if cache_key in _PROBE_CACHE:
                return dict(_PROBE_CACHE[cache_key])
        except OSError:
            cache_key = None

    cmd = [
        _probe_bin(), "-v", "error",
        "-show_entries",
        "stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,duration,pix_fmt,bit_rate,nb_frames:stream_disposition=attached_pic",
        "-show_entries", "format=duration,bit_rate,size",
        "-of", "json", str(p),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        data = json.loads(res.stdout or "{}")
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        v_stream = next((s for s in streams if s.get("codec_type") == "video"
                         and not s.get("disposition", {}).get("attached_pic")), {})
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        fmt_dur = float(fmt.get("duration") or 0.0)
        v_dur = float(v_stream.get("duration") or fmt_dur or 0.0)
        a_dur = float((a_stream or {}).get("duration") or v_dur or fmt_dur or 0.0)

        r_raw = v_stream.get("r_frame_rate", "")
        avg_raw = v_stream.get("avg_frame_rate", "")
        r_val = _parse_rate(r_raw)
        avg_val = _parse_rate(avg_raw)

        try:
            nb_frames = int(v_stream.get("nb_frames") or 0)
        except (TypeError, ValueError):
            nb_frames = 0
        est_fps = (nb_frames / v_dur) if (nb_frames > 0 and v_dur > 0) else 0.0

        is_vfr = (
            r_val > 240.0
            or (0.5 <= avg_val <= 240.0 and 0.5 <= r_val <= 240.0 and abs(r_val - avg_val) > 0.5)
        )

        if 0.5 <= avg_val <= 240.0 and (r_val > 240.0 or r_val <= 0 or abs(r_val - avg_val) > 0.5):
            fps, fps_str = _canonical_rate(avg_raw, avg_val)
        elif 0.5 <= r_val <= 240.0:
            fps, fps_str = _canonical_rate(r_raw, r_val)
        elif 0.5 <= est_fps <= 240.0:
            fps, fps_str = _canonical_rate(None, round(est_fps, 3))
        else:
            fps, fps_str = 30.0, "30/1"

        bit_rate = int(v_stream.get("bit_rate") or fmt.get("bit_rate") or 0)
        if bit_rate <= 0 and v_dur > 0 and p.is_file():
            bit_rate = int(p.stat().st_size * 8 / v_dur)

        size_mb = round(p.stat().st_size / (1024 * 1024), 2) if p.is_file() else 0.0
        result = {
            "exists": p.is_file(),
            "path": str(p),
            "filename": p.name,
            "codec_name": v_stream.get("codec_name", "unknown"),
            "width": int(v_stream.get("width") or 1920),
            "height": int(v_stream.get("height") or 1080),
            "pix_fmt": v_stream.get("pix_fmt", "yuv420p"),
            "fps": fps,
            "fps_str": fps_str,
            "grid_fps": round(fps, 3) or 30.0,
            "r_fps": round(r_val, 3) if r_val else 0.0,
            "avg_fps": round(avg_val, 3) if avg_val else 0.0,
            "is_vfr": is_vfr,
            "duration": round(max(v_dur, fmt_dur), 6),
            "audio_duration": round(a_dur, 6) if a_stream else 0.0,
            "has_audio": a_stream is not None,
            "bit_rate": bit_rate,
            "size_mb": size_mb,
        }
        if cache_key is not None and result["exists"]:
            if len(_PROBE_CACHE) > 32:
                _PROBE_CACHE.clear()
            _PROBE_CACHE[cache_key] = dict(result)
        return result
    except Exception:
        size_mb = round(p.stat().st_size / (1024 * 1024), 2) if p.is_file() else 0.0
        return {
            "exists": p.is_file(),
            "path": str(p),
            "filename": p.name,
            "codec_name": "unknown",
            "width": 1920,
            "height": 1080,
            "pix_fmt": "yuv420p",
            "fps": 30.0,
            "fps_str": "30/1",
            "grid_fps": 30.0,
            "r_fps": 30.0,
            "avg_fps": 30.0,
            "is_vfr": False,
            "duration": 0.0,
            "audio_duration": 0.0,
            "has_audio": False,
            "bit_rate": 0,
            "size_mb": size_mb,
        }


def _probe_last_video_pts(path: Path, duration: float) -> Optional[float]:
    """Find the last video packet PTS so seeks near static VFR tails never miss the held frame."""
    bin_path = _probe_bin()
    if duration > 25.0:
        tail_start = max(0.0, duration - 25.0)
        res = subprocess.run(
            [
                bin_path, "-v", "error",
                "-select_streams", "v:0",
                "-read_intervals", f"{tail_start:.2f}%",
                "-show_entries", "packet=pts_time",
                "-of", "csv=p=0",
                str(path),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        pts_vals = []
        for line in (res.stdout or "").splitlines():
            line = line.strip()
            if not line or line == "N/A":
                continue
            try:
                pts_vals.append(float(line))
            except ValueError:
                pass
        if pts_vals:
            return max(pts_vals)

    res = subprocess.run(
        [
            bin_path, "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "packet=pts_time",
            "-of", "csv=p=0",
            str(path),
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    pts_vals = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if not line or line == "N/A":
            continue
        try:
            pts_vals.append(float(line))
        except ValueError:
            pass
    return max(pts_vals) if pts_vals else None


def resolve_camera_and_screen_rates(
    project: Any,
    screen_specs: Optional[Dict[str, Any]] = None,
    fps_mode: str = "match_camera",
) -> Dict[str, Any]:
    """Resolve camera master FPS (matching video_assembler.py) and target companion output FPS."""
    cam_path = Path(getattr(project, "video_path", "") or "")
    if cam_path.is_file():
        cam_specs = probe_media_specs(cam_path)
        cam_true_fps = float(cam_specs["fps"])
        cam_fps_str = cam_specs["fps_str"]
        cam_grid_fps = float(cam_specs["grid_fps"])
    else:
        raw_fps = float(getattr(project, "fps", 30.0) or 30.0)
        cam_true_fps, cam_fps_str = _canonical_rate(None, raw_fps)
        cam_grid_fps = round(cam_true_fps, 3) or 30.0

    mode = fps_mode if fps_mode in ("match_camera", "preserve_screen") else "match_camera"
    if mode == "preserve_screen" and screen_specs and float(screen_specs.get("fps") or 0.0) >= 1.0:
        out_fps = float(screen_specs["fps"])
        out_fps_str = str(screen_specs.get("fps_str") or f"{round(out_fps, 3):.3f}")
    else:
        mode = "match_camera"
        out_fps = cam_true_fps
        out_fps_str = cam_fps_str

    return {
        "fps_mode": mode,
        "cam_grid_fps": cam_grid_fps,
        "cam_true_fps": cam_true_fps,
        "cam_fps_str": cam_fps_str,
        "out_fps": out_fps,
        "out_fps_str": out_fps_str,
    }


def compute_synced_piece_plan(
    keep_segments: List[Dict[str, float]],
    cam_grid_fps: float,
    cam_true_fps: float,
    out_fps: float,
    sync_offset_sec: float = 0.0,
) -> List[Dict[str, Any]]:
    """
    Build frame-accurate keep pieces with cumulative deadline locking so multi-cut
    companion exports never drift from the camera First Cut MP4.
    """
    cam_segments = align_to_frames(keep_segments, cam_grid_fps)
    pieces: List[Dict[str, Any]] = []

    same_rate = abs(out_fps - cam_true_fps) < 1e-4
    tl_cursor = 0.0
    cum_out_cursor = 0
    out_tl_cursor = 0.0

    for idx, (cam_s, cam_e, cam_n_frames) in enumerate(cam_segments):
        master_dur = cam_n_frames / cam_true_fps
        tl_before = tl_cursor
        tl_after = tl_before + master_dur
        tl_cursor = tl_after

        if same_rate:
            out_frames = cam_n_frames
            cum_after = cum_out_cursor + out_frames
        else:
            cum_after = int(round(tl_after * out_fps))
            out_frames = cum_after - cum_out_cursor

        if out_frames <= 0:
            continue

        actual_out_dur = out_frames / out_fps
        scr_s = cam_s + float(sync_offset_sec)
        scr_e = scr_s + actual_out_dur

        pieces.append({
            "index": len(pieces) + 1,
            "source_segment_index": idx + 1,
            "camera_start": round(cam_s, 6),
            "camera_end": round(cam_e, 6),
            "camera_frames": cam_n_frames,
            "screen_start": round(scr_s, 6),
            "screen_end": round(scr_e, 6),
            "out_frames": out_frames,
            "out_fps": out_fps,
            "timeline_start": round(out_tl_cursor, 6),
            "timeline_end": round(out_tl_cursor + actual_out_dur, 6),
            "duration": round(actual_out_dur, 6),
            "master_duration": round(master_dur, 6),
        })
        cum_out_cursor = cum_after
        out_tl_cursor += actual_out_dur

    return pieces


def compute_multipart_synced_plan(
    keep_segments: List[Dict[str, float]],
    timeline_parts: List[Dict[str, Any]],
    cam_grid_fps: float,
    cam_true_fps: float,
    out_fps: float,
) -> List[Dict[str, Any]]:
    """Build frame-accurate synced screen/blank pieces across multiple ordered spoken parts.

    Every parent camera keep segment splits cleanly across any `camera_only` / `paired`
    part boundaries it spans, while locking `sum(sub_out_frames) == seg_total_out_frames`
    so the assembled `_SCREEN.mp4` matches `_v{n}.mp4` frame-for-frame.
    """
    if not timeline_parts:
        return [
            {
                **p,
                "kind": "screen",
                "has_screen_footage": True,
                "part_index": 0,
                "part_type": "paired",
                "part_label": "Paired Screen",
                "screen_path": None,
                "scr_trim_start": 0.0,
                "scr_trim_end": 0.0,
                "scr_raw_duration": 0.0,
                "mute_audio": False,
            }
            for p in compute_synced_piece_plan(
                keep_segments=keep_segments,
                cam_grid_fps=cam_grid_fps,
                cam_true_fps=cam_true_fps,
                out_fps=out_fps,
                sync_offset_sec=0.0,
            )
        ]

    cam_segments = align_to_frames(keep_segments, cam_grid_fps)
    norm_parts = [dict(p) for p in sorted(timeline_parts, key=lambda x: float(x.get("raw_start", 0.0)))]
    norm_parts[0]["raw_start"] = min(0.0, float(norm_parts[0].get("raw_start", 0.0)))
    for k in range(len(norm_parts) - 1):
        norm_parts[k + 1]["raw_start"] = float(norm_parts[k].get("raw_end", 0.0))
    if cam_segments:
        max_cam_e = max(c_e for _, c_e, _ in cam_segments)
        if max_cam_e > float(norm_parts[-1].get("raw_end", 0.0)):
            norm_parts[-1]["raw_end"] = max_cam_e

    pieces: List[Dict[str, Any]] = []
    same_rate = abs(out_fps - cam_true_fps) < 1e-4
    tl_cursor = 0.0
    cum_out_cursor = 0
    out_tl_cursor = 0.0

    for idx, (cam_s, cam_e, cam_n_frames) in enumerate(cam_segments):
        master_dur = cam_n_frames / cam_true_fps
        seg_tl_start = tl_cursor
        seg_tl_end = seg_tl_start + master_dur
        tl_cursor = seg_tl_end

        seg_out_start_f = cum_out_cursor
        if same_rate:
            seg_out_end_f = seg_out_start_f + cam_n_frames
        else:
            seg_out_end_f = int(round(seg_tl_end * out_fps))
        seg_total_out_frames = seg_out_end_f - seg_out_start_f
        if seg_total_out_frames <= 0:
            continue

        sub_spans: List[Tuple[float, float, Dict[str, Any]]] = []
        for p in norm_parts:
            ov_s = max(cam_s, float(p.get("raw_start", 0.0)))
            ov_e = min(cam_e, float(p.get("raw_end", 0.0)))
            if ov_e - ov_s > 1e-4:
                sub_spans.append((ov_s, ov_e, p))
        if not sub_spans:
            fallback_p = next(
                (p for p in norm_parts if float(p.get("raw_start", 0.0)) <= cam_s <= float(p.get("raw_end", 0.0))),
                norm_parts[-1],
            )
            sub_spans = [(cam_s, cam_e, fallback_p)]

        seg_cam_dur = max(1e-6, cam_e - cam_s)
        sub_cum_f = seg_out_start_f

        for j, (sub_s, sub_e, p) in enumerate(sub_spans):
            if j < len(sub_spans) - 1:
                frac = min(1.0, max(0.0, (sub_e - cam_s) / seg_cam_dur))
                target_end_f = int(round((seg_tl_start + frac * master_dur) * out_fps))
                sub_frames = max(0, min(seg_out_end_f, target_end_f) - sub_cum_f)
            else:
                sub_frames = max(0, seg_out_end_f - sub_cum_f)

            if sub_frames <= 0:
                continue

            actual_out_dur = sub_frames / out_fps
            sub_cam_frames = sub_frames if same_rate else max(1, int(round(actual_out_dur * cam_true_fps)))
            part_type = str(p.get("part_type") or "camera_only")
            part_idx = int(p.get("part_index", 0))
            part_label = str(p.get("label") or f"Part {part_idx + 1}")
            scr_path = p.get("screen_path")
            has_screen = (part_type == "paired") and bool(scr_path)

            if has_screen:
                local_s = sub_s - float(p.get("raw_start", 0.0))
                scr_trim_s = float(p.get("scr_trim_start") or 0.0)
                scr_raw_dur = float(p.get("scr_raw_duration") or 0.0)
                scr_trim_e_val = p.get("scr_trim_end")
                scr_trim_e = float(scr_trim_e_val) if (scr_trim_e_val is not None and float(scr_trim_e_val) > 0) else scr_raw_dur
                part_offset = float(p.get("sync_offset_sec") or 0.0)
                scr_s = scr_trim_s + part_offset + local_s
                scr_e = scr_s + actual_out_dur
                pieces.append({
                    "index": len(pieces) + 1,
                    "source_segment_index": idx + 1,
                    "kind": "screen",
                    "has_screen_footage": True,
                    "part_index": part_idx,
                    "part_type": "paired",
                    "part_label": part_label,
                    "camera_start": round(sub_s, 6),
                    "camera_end": round(sub_e, 6),
                    "camera_frames": sub_cam_frames,
                    "screen_path": scr_path,
                    "screen_start": round(scr_s, 6),
                    "screen_end": round(scr_e, 6),
                    "scr_trim_start": round(scr_trim_s, 6),
                    "scr_trim_end": round(scr_trim_e, 6),
                    "scr_raw_duration": round(scr_raw_dur, 6),
                    "mute_audio": bool(p.get("mute_audio", True)),
                    "out_frames": sub_frames,
                    "out_fps": out_fps,
                    "timeline_start": round(out_tl_cursor, 6),
                    "timeline_end": round(out_tl_cursor + actual_out_dur, 6),
                    "duration": round(actual_out_dur, 6),
                })
            else:
                pieces.append({
                    "index": len(pieces) + 1,
                    "source_segment_index": idx + 1,
                    "kind": "blank",
                    "has_screen_footage": False,
                    "part_index": part_idx,
                    "part_type": part_type,
                    "part_label": part_label,
                    "camera_start": round(sub_s, 6),
                    "camera_end": round(sub_e, 6),
                    "camera_frames": sub_cam_frames,
                    "screen_path": None,
                    "screen_start": None,
                    "screen_end": None,
                    "scr_trim_start": 0.0,
                    "scr_trim_end": 0.0,
                    "scr_raw_duration": 0.0,
                    "mute_audio": True,
                    "out_frames": sub_frames,
                    "out_fps": out_fps,
                    "timeline_start": round(out_tl_cursor, 6),
                    "timeline_end": round(out_tl_cursor + actual_out_dur, 6),
                    "duration": round(actual_out_dur, 6),
                })

            sub_cum_f += sub_frames
            out_tl_cursor += actual_out_dur

        cum_out_cursor = sub_cum_f

    return pieces


def _multi_angle_exact_spans(part: Optional[Dict[str, Any]], cam_s: float, cam_e: float) -> Optional[Dict[str, Any]]:
    """Map `[cam_s, cam_e]` inside assembled RAW timeline to full-precision Angle 1 & Angle 2 source times."""
    if not part or part.get("part_type") != "multi_angle":
        return None
    active = str(part.get("active_angle") or "angle1").lower()
    alternate = "angle1" if active == "angle2" else "angle2"
    offset = float(part.get("angle2_sync_offset_sec") or 0.0)
    local_s = max(0.0, cam_s - float(part.get("raw_start", 0.0)))
    dur = max(0.0, cam_e - cam_s)
    if active == "angle2":
        a2_base = float(part.get("angle2_trim_start") if part.get("angle2_trim_start") is not None else (part.get("cam_trim_start") or 0.0))
        a2_s = a2_base + local_s
        a1_s = a2_s - offset
    else:
        a1_base = float(part.get("angle1_trim_start") if part.get("angle1_trim_start") is not None else (part.get("cam_trim_start") or 0.0))
        a1_s = a1_base + local_s
        a2_s = a1_s + offset
    return {
        "active_angle": active,
        "alternate_angle": alternate,
        "audio_source": str(part.get("audio_source") or "angle1"),
        "angle2_sync_offset_sec": round(offset, 6),
        "alignment_confidence": part.get("angle_alignment_confidence"),
        "angle1_path": part.get("angle1_path"),
        "angle1_start_sec": round(a1_s, 6),
        "angle1_end_sec": round(a1_s + dur, 6),
        "angle2_path": part.get("angle2_path"),
        "angle2_start_sec": round(a2_s, 6),
        "angle2_end_sec": round(a2_s + dur, 6),
    }


def _multi_angle_span_info(part: Optional[Dict[str, Any]], cam_s: float, cam_e: float) -> Optional[Dict[str, Any]]:
    """Map `[cam_s, cam_e]` inside assembled RAW timeline to exact Angle 1 & Angle 2 source times."""
    exact = _multi_angle_exact_spans(part, cam_s, cam_e)
    if exact is None:
        return None
    exact["angle2_sync_offset_sec"] = round(float(exact["angle2_sync_offset_sec"]), 4)
    exact["angle1_start_sec"] = round(float(exact["angle1_start_sec"]), 3)
    exact["angle1_end_sec"] = round(float(exact["angle1_end_sec"]), 3)
    exact["angle2_start_sec"] = round(float(exact["angle2_start_sec"]), 3)
    exact["angle2_end_sec"] = round(float(exact["angle2_end_sec"]), 3)
    return exact


def build_timeline_cut_manifest(
    project: Any,
    companion_path: Optional[str] = None,
    sync_offset_sec: Optional[float] = None,
    mute_audio: Optional[bool] = None,
    fps_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Build structured JSON manifest containing all kept segments & removed intervals."""
    timeline_parts = list(getattr(project, "timeline_parts", []) or [])
    broll_clips = list(getattr(project, "broll_clips", []) or [])
    is_multipart = len(timeline_parts) > 0

    comp_path = companion_path if companion_path is not None else getattr(project, "companion_video_path", None)
    offset = float(
        sync_offset_sec
        if sync_offset_sec is not None
        else getattr(project, "companion_sync_offset_sec", 0.0)
    )
    mute = bool(
        mute_audio
        if mute_audio is not None
        else getattr(project, "companion_mute_audio", True)
    )
    f_mode = str(
        fps_mode
        if fps_mode is not None
        else getattr(project, "companion_fps_mode", "match_camera")
    )

    if is_multipart:
        first_paired = next((p for p in timeline_parts if p.get("part_type") == "paired" and p.get("screen_path")), None)
        ref_scr_path = first_paired["screen_path"] if first_paired else None
        screen_specs = probe_media_specs(ref_scr_path) if ref_scr_path and Path(ref_scr_path).is_file() else None
        rates = resolve_camera_and_screen_rates(project, screen_specs=screen_specs, fps_mode=f_mode)
        keeps = project.compute_keep_segments()
        cuts = project.compute_cut_intervals()
        pieces = compute_multipart_synced_plan(
            keep_segments=keeps,
            timeline_parts=timeline_parts,
            cam_grid_fps=rates["cam_grid_fps"],
            cam_true_fps=rates["cam_true_fps"],
            out_fps=rates["out_fps"],
        )
        part_by_idx = {int(pt.get("part_index", i)): pt for i, pt in enumerate(timeline_parts)}
        kept_entries = []
        for p in pieces:
            owner = part_by_idx.get(int(p["part_index"]))
            item = {
                "index": p["index"],
                "part_index": p["part_index"],
                "part_type": p["part_type"],
                "part_label": p["part_label"],
                "has_screen_footage": p["has_screen_footage"],
                "camera_start_sec": round(p["camera_start"], 3),
                "camera_end_sec": round(p["camera_end"], 3),
                "screen_source_path": p["screen_path"],
                "screen_start_sec": round(p["screen_start"], 3) if p["screen_start"] is not None else None,
                "screen_end_sec": round(p["screen_end"], 3) if p["screen_end"] is not None else None,
                "timeline_start_sec": round(p["timeline_start"], 3),
                "timeline_end_sec": round(p["timeline_end"], 3),
                "duration_sec": round(p["duration"], 3),
                "camera_frames": p["camera_frames"],
                "screen_frames": p["out_frames"],
            }
            ma = _multi_angle_span_info(owner, p["camera_start"], p["camera_end"])
            if ma is not None:
                item["multi_angle"] = ma
            kept_entries.append(item)

        norm_parts = sorted(timeline_parts, key=lambda x: float(x.get("raw_start", 0.0)))
        removed_entries = []
        for i, c in enumerate(cuts):
            cs = float(c["start"])
            ce = float(c["end"])
            mid = (cs + ce) * 0.5
            owner = next(
                (pt for pt in norm_parts if float(pt.get("raw_start", 0.0)) <= mid <= float(pt.get("raw_end", 0.0))),
                norm_parts[-1],
            )
            has_scr = (owner.get("part_type") == "paired") and bool(owner.get("screen_path"))
            if has_scr:
                local_cs = cs - float(owner.get("raw_start", 0.0))
                scr_base = float(owner.get("scr_trim_start") or 0.0) + float(owner.get("sync_offset_sec") or 0.0)
                rm_scr_s = round(scr_base + local_cs, 3)
                rm_scr_e = round(rm_scr_s + max(0.0, ce - cs), 3)
            else:
                rm_scr_s = None
                rm_scr_e = None
            rm_item = {
                "index": i + 1,
                "part_index": int(owner.get("part_index", 0)),
                "part_type": owner.get("part_type", "camera_only"),
                "has_screen_footage": has_scr,
                "camera_start_sec": round(cs, 3),
                "camera_end_sec": round(ce, 3),
                "screen_start_sec": rm_scr_s,
                "screen_end_sec": rm_scr_e,
                "duration_sec": round(max(0.0, ce - cs), 3),
            }
            ma = _multi_angle_span_info(owner, cs, ce)
            if ma is not None:
                rm_item["multi_angle"] = ma
            removed_entries.append(rm_item)
    else:
        screen_specs = probe_media_specs(comp_path) if comp_path and Path(comp_path).is_file() else None
        rates = resolve_camera_and_screen_rates(project, screen_specs=screen_specs, fps_mode=f_mode)
        keeps = project.compute_keep_segments()
        cuts = project.compute_cut_intervals()
        pieces = compute_synced_piece_plan(
            keep_segments=keeps,
            cam_grid_fps=rates["cam_grid_fps"],
            cam_true_fps=rates["cam_true_fps"],
            out_fps=rates["out_fps"],
            sync_offset_sec=offset,
        )
        kept_entries = [
            {
                "index": p["index"],
                "camera_start_sec": round(p["camera_start"], 3),
                "camera_end_sec": round(p["camera_end"], 3),
                "screen_start_sec": round(p["screen_start"], 3),
                "screen_end_sec": round(p["screen_end"], 3),
                "timeline_start_sec": round(p["timeline_start"], 3),
                "timeline_end_sec": round(p["timeline_end"], 3),
                "duration_sec": round(p["duration"], 3),
                "camera_frames": p["camera_frames"],
                "screen_frames": p["out_frames"],
            }
            for p in pieces
        ]
        removed_entries = [
            {
                "index": i + 1,
                "camera_start_sec": round(float(c["start"]), 3),
                "camera_end_sec": round(float(c["end"]), 3),
                "screen_start_sec": round(float(c["start"]) + offset, 3),
                "screen_end_sec": round(float(c["end"]) + offset, 3),
                "duration_sec": round(max(0.0, float(c["end"]) - float(c["start"])), 3),
            }
            for i, c in enumerate(cuts)
        ]

    total_edited_dur = sum(p["duration"] for p in pieces)
    total_removed_dur = sum(max(0.0, float(c["end"]) - float(c["start"])) for c in cuts)
    total_out_frames = sum(p["out_frames"] for p in pieces)

    manifest = {
        "schema": "scriptcut_companion_timeline_v1",
        "is_multipart": is_multipart,
        "project_name": getattr(project, "project_name", "Project"),
        "project_id": getattr(project, "project_id", ""),
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "camera_source": {
            "path": getattr(project, "video_path", ""),
            "raw_duration_sec": round(float(getattr(project, "raw_duration", 0.0)), 3),
            "fps": round(rates["cam_true_fps"], 3),
            "fps_str": rates["cam_fps_str"],
            "width": int(getattr(project, "orig_width", 1920) or 1920),
            "height": int(getattr(project, "orig_height", 1080) or 1080),
        },
        "companion_source": screen_specs,
        "sync_settings": {
            "sync_offset_sec": round(offset, 6),
            "mute_audio": mute,
            "fps_mode": rates["fps_mode"],
            "target_out_fps": round(rates["out_fps"], 3),
            "target_out_fps_str": rates["out_fps_str"],
        },
        "summary": {
            "is_multipart": is_multipart,
            "broll_clips_count": len(broll_clips),
            "multi_angle_parts_count": sum(1 for pt in timeline_parts if pt.get("part_type") == "multi_angle"),
            "paired_screen_parts_count": sum(1 for pt in timeline_parts if pt.get("part_type") == "paired"),
            "raw_duration_sec": round(float(getattr(project, "raw_duration", 0.0)), 3),
            "edited_duration_sec": round(total_edited_dur, 3),
            "removed_duration_sec": round(total_removed_dur, 3),
            "kept_segments_count": len(kept_entries),
            "removed_intervals_count": len(removed_entries),
            "total_output_frames": total_out_frames,
            "is_reordered": project.is_reordered() if hasattr(project, "is_reordered") else False,
        },
        "kept_segments": kept_entries,
        "removed_intervals": removed_entries,
    }
    if is_multipart or broll_clips:
        manifest["timeline_parts"] = timeline_parts
        manifest["broll_clips"] = broll_clips
    return manifest


def build_companion_audio_graph(pieces: List[Dict[str, Any]], scr_audio_dur: float) -> Tuple[str, bool]:
    """
    Build a single continuous filter_complex audio graph across all kept pieces,
    padding with stereo silence wherever `sync_offset_sec` puts a piece outside [0, scr_audio_dur].
    """
    overlap_indices = [
        i for i, p in enumerate(pieces)
        if min(scr_audio_dur, p["screen_end"]) > max(0.0, p["screen_start"]) + 0.005
    ]
    uses_input = len(overlap_indices) > 0
    parts: List[str] = []
    split_map: Dict[int, str] = {}

    if len(overlap_indices) > 1:
        parts.append(
            f"[0:a]asplit={len(overlap_indices)}"
            + "".join(f"[asrc{k}]" for k in range(len(overlap_indices)))
        )
        for k, idx in enumerate(overlap_indices):
            split_map[idx] = f"[asrc{k}]"
    elif len(overlap_indices) == 1:
        split_map[overlap_indices[0]] = "[0:a]"

    piece_labels: List[str] = []
    for i, p in enumerate(pieces):
        scr_s = float(p["screen_start"])
        scr_e = float(p["screen_end"])
        target_dur = float(p["out_frames"]) / float(p["out_fps"])

        if i not in split_map:
            parts.append(
                f"anullsrc=r=48000:cl=stereo:d={target_dur:.6f},aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[p{i}]"
            )
            piece_labels.append(f"[p{i}]")
            continue

        pre_sil = min(target_dur, max(0.0, -scr_s))
        ov_s = max(0.0, scr_s)
        ov_e = min(scr_audio_dur, scr_e)
        mid_target = max(0.0, target_dur - pre_sil)
        ov_dur = min(mid_target, max(0.0, ov_e - ov_s))

        f = (
            f"{split_map[i]}atrim=start={ov_s:.6f}:end={ov_s + ov_dur:.6f},"
            f"asetpts=PTS-STARTPTS,"
            f"aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        )
        if ov_dur >= 0.03:
            f += f",afade=t=in:ss=0:d={FADE_SEC},afade=t=out:st={max(0.0, ov_dur - FADE_SEC):.6f}:d={FADE_SEC}"
        if mid_target > 0.001:
            f += f",apad=whole_dur={mid_target:.6f},atrim=start=0:end={mid_target:.6f}"

        if pre_sil > 0.001:
            parts.append(
                f"anullsrc=r=48000:cl=stereo:d={pre_sil:.6f},aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[pre{i}]"
            )
            parts.append(f + f"[mid{i}]")
            parts.append(f"[pre{i}][mid{i}]concat=n=2:v=0:a=1[p{i}]")
        else:
            parts.append(f + f"[p{i}]")
        piece_labels.append(f"[p{i}]")

    parts.append("".join(piece_labels) + f"concat=n={len(piece_labels)}:v=0:a=1[aout]")
    return ";".join(parts), uses_input


def _render_video_chunk(
    companion_p: Path,
    chunk_path: Path,
    piece: Dict[str, Any],
    scr_specs: Dict[str, Any],
    last_v_pts: Optional[float],
    out_fps_str: str,
    enc_w: int,
    enc_h: int,
    needs_scale: bool,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    enc_pix_fmt: str,
    gop_size: str,
) -> None:
    """Render one frame-accurate video-only chunk from the companion screen recording."""
    scr_s = float(piece["screen_start"])
    scr_e = float(piece["screen_end"])
    out_frames = int(piece["out_frames"])
    out_fps = float(piece["out_fps"])
    scr_dur = float(scr_specs.get("duration") or 0.0)

    scale_suffix = f",scale={enc_w}:{enc_h}" if needs_scale else ""

    # Wholly before 0.0 or wholly past source duration -> solid black slate of exact frame count
    if scr_e <= 0.0 or (scr_dur > 0.0 and scr_s >= scr_dur - 1e-3):
        cmd = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s={enc_w}x{enc_h}:r={out_fps_str}",
            "-frames:v", str(out_frames),
            "-an",
            *v_encoder_args,
            str(chunk_path),
        ]
        _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)
        return

    if scr_s < 0.0:
        pre_frames = min(out_frames, int(round((-scr_s) * out_fps)))
        if pre_frames >= out_frames:
            cmd = [
                FFMPEG_BIN, "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c=black:s={enc_w}x{enc_h}:r={out_fps_str}",
                "-frames:v", str(out_frames),
                "-an",
                *v_encoder_args,
                str(chunk_path),
            ]
            _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)
            return
        seek_s = 0.0
        vf = (
            f"tpad=stop=-1:stop_mode=clone,"
            f"fps={out_fps_str}:start_time=0,"
            f"trim=start=0,"
            f"setpts=PTS-STARTPTS,"
            f"tpad=start={pre_frames}:start_mode=add:color=black"
            f"{scale_suffix}"
        )
    else:
        max_seek = (last_v_pts - 0.05) if (last_v_pts is not None and last_v_pts > 0.1) else scr_s
        seek_s = max(0.0, min(scr_s, max_seek))
        trim_s = max(0.0, scr_s - 0.0005)
        vf = (
            f"tpad=stop=-1:stop_mode=clone,"
            f"fps={out_fps_str}:start_time={scr_s:.6f},"
            f"trim=start={trim_s:.6f},"
            f"setpts=PTS-STARTPTS"
            f"{scale_suffix}"
        )

    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-noaccurate_seek", "-copyts",
        "-ss", f"{seek_s:.6f}",
        "-i", str(companion_p),
        "-frames:v", str(out_frames),
        "-map", "0:v:0", "-an",
        "-vf", vf,
        "-avoid_negative_ts", "make_zero",
        *v_encoder_args,
        str(chunk_path),
    ]
    _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)


def _run_with_encoder_fallback(
    cmd: List[str],
    v_encoder_args: List[str],
    bitrate_args: List[str],
    enc_pix_fmt: str,
    gop_size: str,
) -> None:
    """Run `cmd` (which encodes with hevc_nvenc); if that fails, retry with each later encoder of the
    shared HEVC chain that this FFmpeg has. The shipped LGPL FFmpeg has no libx265, so the old
    libx265 fallback failed on every PC without an NVIDIA GPU."""
    try:
        subprocess.run(cmd, check=True)
        return
    except subprocess.CalledProcessError as exc:
        last_error = exc
    bitrate = 0
    if "-b:v" in bitrate_args:
        try:
            bitrate = int(bitrate_args[bitrate_args.index("-b:v") + 1])
        except (IndexError, ValueError):
            bitrate = 0
    v_idx = cmd.index("-c:v")
    for enc in encoders.fallbacks(FFMPEG_BIN, after="hevc_nvenc", family="hevc"):
        fallback_cmd = list(cmd)
        fallback_cmd[v_idx:v_idx + len(v_encoder_args)] = encoders.video_args(
            enc, bitrate=bitrate, ten_bit=(enc_pix_fmt == "p010le"), gop=int(gop_size or 30),
        )
        try:
            subprocess.run(fallback_cmd, check=True)
            return
        except subprocess.CalledProcessError as exc:
            last_error = exc
    raise last_error


def _hvc1_tag_for(first_chunk: Optional[Path]) -> List[str]:
    """`-tag:v hvc1` only when the encoded chunks are HEVC (a fallback encoder may have made H.264)."""
    if first_chunk is None:
        return ["-tag:v", "hvc1"]
    codec = probe_media_specs(first_chunk, use_cache=False).get("codec_name")
    return ["-tag:v", "hvc1"] if codec in ("hevc", "unknown", None) else []


def assemble_companion_video(
    companion_video: str,
    output_video: str,
    keep_segments: List[Dict[str, float]],
    camera_video: Optional[str] = None,
    camera_fps: Optional[float] = None,
    sync_offset_sec: float = 0.0,
    mute_audio: bool = True,
    fps_mode: str = "match_camera",
    progress_callback: Optional[Callable[[float, str, str], None]] = None,
) -> Dict[str, Any]:
    """
    Cut & reassemble a companion screen recording using exact timeline keep_segments
    derived from the primary camera edit.
    """
    def report_progress(pct: float, stage: str, detail: str):
        if progress_callback:
            try:
                progress_callback(float(pct), str(stage), str(detail))
            except Exception:
                pass

    comp_p = Path(companion_video).resolve()
    out_p = Path(output_video).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)

    if not comp_p.is_file():
        raise FileNotFoundError(f"Companion screen video not found: {companion_video}")
    if not keep_segments:
        raise ValueError("No keep segments provided")

    t0 = time.time()
    report_progress(2.0, "probing_screen", "Analyzing screen recording specs & keyframe layout...")

    scr_specs = probe_media_specs(comp_p)
    last_v_pts = _probe_last_video_pts(comp_p, float(scr_specs.get("duration") or 0.0))

    if camera_video and Path(camera_video).is_file():
        cam_specs = probe_media_specs(camera_video)
        cam_true_fps = float(cam_specs["fps"])
        cam_fps_str = cam_specs["fps_str"]
        cam_grid_fps = float(cam_specs["grid_fps"])
    else:
        raw_cfps = float(camera_fps or 30.0)
        cam_true_fps, cam_fps_str = _canonical_rate(None, raw_cfps)
        cam_grid_fps = round(cam_true_fps, 3) or 30.0

    mode = fps_mode if fps_mode in ("match_camera", "preserve_screen") else "match_camera"
    if mode == "preserve_screen" and float(scr_specs.get("fps") or 0.0) >= 1.0:
        out_fps = float(scr_specs["fps"])
        out_fps_str = scr_specs["fps_str"]
    else:
        mode = "match_camera"
        out_fps = cam_true_fps
        out_fps_str = cam_fps_str

    pieces = compute_synced_piece_plan(
        keep_segments=keep_segments,
        cam_grid_fps=cam_grid_fps,
        cam_true_fps=cam_true_fps,
        out_fps=out_fps,
        sync_offset_sec=sync_offset_sec,
    )
    if not pieces:
        raise ValueError("No companion pieces are at least one frame long")

    src_w = int(scr_specs.get("width") or 1920)
    src_h = int(scr_specs.get("height") or 1080)
    enc_w = (src_w // 2) * 2 or 2
    enc_h = (src_h // 2) * 2 or 2
    needs_scale = (enc_w != src_w) or (enc_h != src_h)

    src_pix = scr_specs.get("pix_fmt", "yuv420p")
    is_10bit = "10" in src_pix or "p010" in src_pix
    enc_pix_fmt = "p010le" if is_10bit else "yuv420p"
    enc_profile = "main10" if is_10bit else "main"
    gop_size = str(max(1, int(round(out_fps))))

    raw_bitrate = int(scr_specs.get("bit_rate") or 0)
    if raw_bitrate >= 6_000_000:
        bitrate_args = [
            "-b:v", str(raw_bitrate),
            "-maxrate", str(int(raw_bitrate * 1.25)),
            "-bufsize", str(int(raw_bitrate * 2.0)),
        ]
    else:
        # High-detail crisp UI text protection for sparse/VFR screen recordings
        bitrate_args = ["-cq", "16"]

    v_encoder_args = [
        "-c:v", "hevc_nvenc",
        "-preset", "p5",
        "-tune", "uhq",
        "-profile:v", enc_profile,
        "-pix_fmt", enc_pix_fmt,
        *bitrate_args,
        "-tag:v", "hvc1",
        "-g", gop_size,
    ]

    temp_dir = out_p.parent / f"tmp_screen_{int(time.time())}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    chunk_files: List[Path] = []
    audio_path: Optional[Path] = None
    concat_list_path = temp_dir / "chunks.txt"

    try:
        total_pieces = len(pieces)
        for i, piece in enumerate(pieces):
            chunk_path = temp_dir / f"screen_chunk_{i:03d}.mp4"
            chunk_files.append(chunk_path)
            pct = 8.0 + (i / max(total_pieces, 1)) * 72.0
            report_progress(round(pct, 1), "slicing_screen", f"Cutting synced screen clip {i + 1} of {total_pieces}...")
            _render_video_chunk(
                companion_p=comp_p,
                chunk_path=chunk_path,
                piece=piece,
                scr_specs=scr_specs,
                last_v_pts=last_v_pts,
                out_fps_str=out_fps_str,
                enc_w=enc_w,
                enc_h=enc_h,
                needs_scale=needs_scale,
                v_encoder_args=v_encoder_args,
                bitrate_args=bitrate_args,
                enc_pix_fmt=enc_pix_fmt,
                gop_size=gop_size,
            )

        with open(concat_list_path, "w", encoding="utf-8") as f:
            for cp in chunk_files:
                f.write(f"file '{cp.resolve().as_posix()}'\n")

        include_audio = (not mute_audio) and bool(scr_specs.get("has_audio"))
        if include_audio:
            report_progress(83.0, "screen_audio", "Rendering continuous synced companion audio...")
            audio_dur = float(scr_specs.get("audio_duration") or scr_specs.get("duration") or 0.0)
            a_graph, uses_input = build_companion_audio_graph(pieces, audio_dur)
            audio_path = temp_dir / "screen_audio.m4a"
            a_cmd = [FFMPEG_BIN, "-y", "-v", "error"]
            if uses_input:
                a_cmd.extend(["-i", str(comp_p)])
            a_cmd.extend([
                "-filter_complex", a_graph,
                "-map", "[aout]",
                "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
                str(audio_path),
            ])
            subprocess.run(a_cmd, check=True)

        report_progress(92.0, "mux_screen", "Assembling synced companion MP4 (faststart)...")
        cmd_concat = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list_path),
        ]
        if include_audio and audio_path and audio_path.is_file():
            cmd_concat.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"])
        else:
            cmd_concat.extend(["-map", "0:v:0", "-an"])
        cmd_concat.extend([
            "-c", "copy",
            *_hvc1_tag_for(chunk_files[0] if chunk_files else None),
            "-movflags", "+faststart",
            str(out_p),
        ])
        subprocess.run(cmd_concat, check=True)

        report_progress(98.0, "finalizing_screen", "Companion screen video finalized...")
    finally:
        for cp in chunk_files:
            try:
                cp.unlink(missing_ok=True)
            except OSError:
                pass
        if audio_path:
            try:
                audio_path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            concat_list_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            temp_dir.rmdir()
        except OSError:
            pass

    elapsed = round(time.time() - t0, 1)
    size_mb = round(out_p.stat().st_size / (1024 * 1024), 2) if out_p.is_file() else 0.0
    total_frames = sum(p["out_frames"] for p in pieces)
    total_dur = round(total_frames / out_fps, 3)

    report_progress(100.0, "complete", "Synced companion screen video finished!")
    return {
        "output_path": str(out_p),
        "size_mb": size_mb,
        "elapsed_sec": elapsed,
        "clips_count": len(pieces),
        "total_frames": total_frames,
        "duration": total_dur,
        "fps": round(out_fps, 3),
        "fps_str": out_fps_str,
        "fps_mode": mode,
        "resolution": f"{enc_w}x{enc_h}",
        "audio_included": (not mute_audio) and bool(scr_specs.get("has_audio")),
        "has_source_audio": bool(scr_specs.get("has_audio")),
        "sync_offset_sec": round(float(sync_offset_sec), 6),
        "pieces": pieces,
    }


def build_multipart_audio_graph(
    pieces: List[Dict[str, Any]],
    audio_specs_by_path: Dict[str, Dict[str, Any]],
    input_paths: List[str],
) -> Tuple[str, bool]:
    """Build multi-input FFmpeg filter_complex audio graph across paired & blank pieces.

    Guarantees:
      - `camera_only` blank pieces and muted paired pieces emit sample-exact digital silence.
      - Paired pieces never leak audio outside `[scr_trim_start, scr_trim_end]`.
      - When a single screen file supplies multiple active pieces, uses explicit `asplit`.
    """
    path_to_in_idx = {p: idx for idx, p in enumerate(input_paths)}
    active_by_in_idx: Dict[int, List[int]] = {}
    piece_clamped_ranges: Dict[int, Tuple[float, float, float, float]] = {}

    for i, piece in enumerate(pieces):
        target_dur = float(piece["out_frames"]) / float(piece["out_fps"])
        if not piece.get("has_screen_footage") or piece.get("mute_audio", True):
            continue
        scr_path = piece.get("screen_path")
        if not scr_path or scr_path not in path_to_in_idx:
            continue
        specs = audio_specs_by_path.get(scr_path) or {}
        if not specs.get("has_audio"):
            continue
        a_dur = float(specs.get("audio_duration") or specs.get("duration") or 0.0)
        trim_min = max(0.0, float(piece.get("scr_trim_start") or 0.0))
        trim_max_cfg = float(piece.get("scr_trim_end") or 0.0)
        trim_max = min(a_dur, trim_max_cfg) if trim_max_cfg > 0 else a_dur
        scr_s = float(piece.get("screen_start") or 0.0)
        scr_e = float(piece.get("screen_end") or scr_s)

        pre_sil = min(target_dur, max(0.0, trim_min - scr_s))
        ov_s = max(trim_min, scr_s)
        ov_e = min(trim_max, scr_e)
        mid_target = max(0.0, target_dur - pre_sil)
        ov_dur = min(mid_target, max(0.0, ov_e - ov_s))
        if ov_dur <= 0.005:
            continue

        in_idx = path_to_in_idx[scr_path]
        active_by_in_idx.setdefault(in_idx, []).append(i)
        piece_clamped_ranges[i] = (pre_sil, ov_s, ov_dur, mid_target)

    uses_input = len(piece_clamped_ranges) > 0
    parts: List[str] = []
    split_map: Dict[int, str] = {}

    for in_idx, piece_indices in active_by_in_idx.items():
        if len(piece_indices) > 1:
            labels = [f"[ain_{in_idx}_{k}]" for k in range(len(piece_indices))]
            parts.append(f"[{in_idx}:a]asplit={len(piece_indices)}" + "".join(labels))
            for k, p_idx in enumerate(piece_indices):
                split_map[p_idx] = labels[k]
        else:
            split_map[piece_indices[0]] = f"[{in_idx}:a]"

    piece_labels: List[str] = []
    for i, piece in enumerate(pieces):
        target_dur = float(piece["out_frames"]) / float(piece["out_fps"])
        if i not in piece_clamped_ranges:
            parts.append(
                f"anullsrc=r=48000:cl=stereo:d={target_dur:.6f},"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[mp{i}]"
            )
            piece_labels.append(f"[mp{i}]")
            continue

        pre_sil, ov_s, ov_dur, mid_target = piece_clamped_ranges[i]
        fade_d = min(FADE_SEC, ov_dur * 0.25)
        f = (
            f"{split_map[i]}atrim=start={ov_s:.6f}:end={ov_s + ov_dur:.6f},"
            f"asetpts=PTS-STARTPTS,"
            f"aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        )
        if ov_dur >= 0.03 and fade_d > 0.0:
            f += f",afade=t=in:ss=0:d={fade_d:.4f},afade=t=out:st={max(0.0, ov_dur - fade_d):.6f}:d={fade_d:.4f}"
        if mid_target > 0.001:
            f += f",apad=whole_dur={mid_target:.6f},atrim=start=0:end={mid_target:.6f}"

        if pre_sil > 0.001:
            parts.append(
                f"anullsrc=r=48000:cl=stereo:d={pre_sil:.6f},"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[mpre{i}]"
            )
            parts.append(f + f"[mmid{i}]")
            parts.append(f"[mpre{i}][mmid{i}]concat=n=2:v=0:a=1[mp{i}]")
        else:
            parts.append(f + f"[mp{i}]")
        piece_labels.append(f"[mp{i}]")

    parts.append("".join(piece_labels) + f"concat=n={len(piece_labels)}:v=0:a=1[aout]")
    return ";".join(parts), uses_input


def _render_multipart_chunk(
    chunk_path: Path,
    piece: Dict[str, Any],
    scr_specs: Optional[Dict[str, Any]],
    last_v_pts: Optional[float],
    out_fps_str: str,
    enc_w: int,
    enc_h: int,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    enc_pix_fmt: str,
    gop_size: str,
) -> None:
    """Render one synced Screen or Blank slate chunk matching exact unified resolution & frame count."""
    out_frames = int(piece["out_frames"])
    out_fps = float(piece["out_fps"])

    def _emit_black():
        cmd_b = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=black:s={enc_w}x{enc_h}:r={out_fps_str}",
            "-frames:v", str(out_frames),
            "-vf", f"setsar=1,format={enc_pix_fmt}",
            "-an",
            *v_encoder_args,
            str(chunk_path),
        ]
        _run_with_encoder_fallback(cmd_b, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)

    if piece.get("kind") == "blank" or not piece.get("has_screen_footage") or not piece.get("screen_path"):
        _emit_black()
        return

    screen_p = Path(piece["screen_path"]).resolve()
    scr_s = float(piece["screen_start"])
    scr_e = float(piece["screen_end"])
    src_dur = float((scr_specs or {}).get("duration") or 0.0)
    trim_min = max(0.0, float(piece.get("scr_trim_start") or 0.0))
    trim_max_cfg = float(piece.get("scr_trim_end") or 0.0)
    if src_dur > 0.0 and trim_max_cfg > 0.0:
        trim_max = min(src_dur, trim_max_cfg)
    elif trim_max_cfg > 0.0:
        trim_max = trim_max_cfg
    else:
        trim_max = src_dur

    half_frame = 0.5 / max(out_fps, 1.0)
    if trim_max <= trim_min + 0.005 or scr_e <= trim_min + 1e-3 or scr_s >= trim_max - half_frame:
        _emit_black()
        return

    pre_frames = 0
    if scr_s < trim_min:
        pre_frames = min(out_frames, int(round((trim_min - scr_s) * out_fps)))
        if pre_frames >= out_frames:
            _emit_black()
            return
        eff_s = trim_min
    else:
        eff_s = scr_s

    max_seek = (last_v_pts - 0.05) if (last_v_pts is not None and last_v_pts > 0.1) else eff_s
    seek_s = max(0.0, min(eff_s, max_seek))
    trim_s = max(trim_min, eff_s - 0.0005)

    # Order is intentional:
    # 1. Scale+pad source onto unified canvas (aspect-safe)
    # 2. Enforce strict upper trim bound `trim=end=trim_max` BEFORE `tpad` so discarded footage can NEVER leak
    # 3. `tpad=stop=-1:stop_mode=clone` holds the last legal frame on both VFR tails & tail overflow
    # 4. `fps` + `trim=start` + `setpts` extracts exact frame grid starting at eff_s
    vf_parts = [
        f"scale=w={enc_w}:h={enc_h}:force_original_aspect_ratio=decrease",
        f"pad={enc_w}:{enc_h}:(ow-iw)/2:(oh-ih)/2:color=black",
        "setsar=1",
        f"trim=end={trim_max:.6f}",
        "tpad=stop=-1:stop_mode=clone",
        f"fps={out_fps_str}:start_time={eff_s:.6f}",
        f"trim=start={trim_s:.6f}",
        "setpts=PTS-STARTPTS",
    ]
    if pre_frames > 0:
        vf_parts.append(f"tpad=start={pre_frames}:start_mode=add:color=black")
    vf_parts.append(f"format={enc_pix_fmt}")
    vf = ",".join(vf_parts)

    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-noaccurate_seek", "-copyts",
        "-ss", f"{seek_s:.6f}",
        "-i", str(screen_p),
        "-frames:v", str(out_frames),
        "-map", "0:v:0", "-an",
        "-vf", vf,
        "-avoid_negative_ts", "make_zero",
        *v_encoder_args,
        str(chunk_path),
    ]
    _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)


def assemble_multipart_screen_video(
    timeline_parts: List[Dict[str, Any]],
    output_video: str,
    keep_segments: List[Dict[str, float]],
    camera_video: Optional[str] = None,
    camera_fps: Optional[float] = None,
    fps_mode: str = "match_camera",
    global_mute_override: Optional[bool] = None,
    progress_callback: Optional[Callable[[float, str, str], None]] = None,
) -> Dict[str, Any]:
    """Export unified `_SCREEN.mp4` aligned 1:1 with edited camera cuts across multi-part timelines.

    - `paired` parts slice their respective side-trimmed screen recording strictly inside `[scr_trim_start, scr_trim_end]`
      + fine `sync_offset_sec`.
    - `camera_only` parts fill their exact kept duration with clean solid-black frames (and stereo digital silence
      when any paired part carries unmuted audio).
    """
    def report_progress(pct: float, stage: str, detail: str):
        if progress_callback:
            try:
                progress_callback(float(pct), str(stage), str(detail))
            except Exception:
                pass

    if not keep_segments:
        raise ValueError("No keep segments provided")
    if not timeline_parts:
        raise ValueError("No timeline parts provided")

    paired_parts = [p for p in timeline_parts if p.get("part_type") == "paired" and p.get("screen_path")]
    if not paired_parts:
        raise ValueError("None of the timeline parts have an attached paired screen recording")

    out_p = Path(output_video).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    report_progress(2.0, "probing_screen", "Analyzing multi-part screen recordings & trim bounds...")

    # Deduplicate & probe each unique screen file once
    scr_specs_by_path: Dict[str, Dict[str, Any]] = {}
    last_v_pts_by_path: Dict[str, Optional[float]] = {}
    for p in paired_parts:
        sp = str(Path(p["screen_path"]).resolve())
        p["screen_path"] = sp
        if sp not in scr_specs_by_path:
            if not Path(sp).is_file():
                raise FileNotFoundError(f"Missing paired screen recording: {sp}")
            sp_info = probe_media_specs(sp)
            scr_specs_by_path[sp] = sp_info
            last_v_pts_by_path[sp] = _probe_last_video_pts(Path(sp), float(sp_info.get("duration") or 0.0))

    # Resolve camera master clock
    if camera_video and Path(camera_video).is_file():
        cam_specs = probe_media_specs(camera_video)
        cam_true_fps = float(cam_specs["fps"])
        cam_fps_str = cam_specs["fps_str"]
        cam_grid_fps = float(cam_specs["grid_fps"])
    else:
        raw_cfps = float(camera_fps or 30.0)
        cam_true_fps, cam_fps_str = _canonical_rate(None, raw_cfps)
        cam_grid_fps = round(cam_true_fps, 3) or 30.0

    first_scr_specs = scr_specs_by_path[paired_parts[0]["screen_path"]]
    mode = fps_mode if fps_mode in ("match_camera", "preserve_screen") else "match_camera"
    if mode == "preserve_screen" and float(first_scr_specs.get("fps") or 0.0) >= 1.0:
        out_fps = float(first_scr_specs["fps"])
        out_fps_str = first_scr_specs["fps_str"]
    else:
        mode = "match_camera"
        out_fps = cam_true_fps
        out_fps_str = cam_fps_str

    pieces = compute_multipart_synced_plan(
        keep_segments=keep_segments,
        timeline_parts=timeline_parts,
        cam_grid_fps=cam_grid_fps,
        cam_true_fps=cam_true_fps,
        out_fps=out_fps,
    )
    if not pieces:
        raise ValueError("No screen pieces are at least one frame long")

    if global_mute_override is not None:
        for pc in pieces:
            if pc.get("has_screen_footage"):
                pc["mute_audio"] = bool(global_mute_override)

    # Unified canvas across all paired screen sources (even dimensions, preserves largest screen sharpness)
    max_w = max(int(s.get("width") or 1920) for s in scr_specs_by_path.values())
    max_h = max(int(s.get("height") or 1080) for s in scr_specs_by_path.values())
    enc_w = (max_w // 2) * 2 or 2
    enc_h = (max_h // 2) * 2 or 2

    is_10bit = any("10" in s.get("pix_fmt", "") or "p010" in s.get("pix_fmt", "") for s in scr_specs_by_path.values())
    enc_pix_fmt = "p010le" if is_10bit else "yuv420p"
    enc_profile = "main10" if is_10bit else "main"
    gop_size = str(max(1, int(round(out_fps))))

    max_br = max(int(s.get("bit_rate") or 0) for s in scr_specs_by_path.values())
    if max_br >= 6_000_000:
        bitrate_args = [
            "-b:v", str(max_br),
            "-maxrate", str(int(max_br * 1.25)),
            "-bufsize", str(int(max_br * 2.0)),
        ]
    else:
        bitrate_args = ["-cq", "16"]

    v_encoder_args = [
        "-c:v", "hevc_nvenc",
        "-preset", "p5",
        "-tune", "uhq",
        "-profile:v", enc_profile,
        "-pix_fmt", enc_pix_fmt,
        *bitrate_args,
        "-tag:v", "hvc1",
        "-g", gop_size,
    ]

    temp_dir = out_p.parent / f"tmp_mpscr_{int(time.time())}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    chunk_files: List[Path] = []
    audio_path: Optional[Path] = None
    audio_script_path: Optional[Path] = None
    concat_list_path = temp_dir / "chunks.txt"

    active_audio_paths = [
        p["screen_path"]
        for p in pieces
        if p.get("has_screen_footage")
        and not p.get("mute_audio", True)
        and p.get("screen_path")
        and scr_specs_by_path.get(p["screen_path"], {}).get("has_audio")
    ]
    unique_audio_paths = list(dict.fromkeys(active_audio_paths))
    include_audio = len(unique_audio_paths) > 0

    try:
        total_pieces = len(pieces)
        for i, piece in enumerate(pieces):
            chunk_path = temp_dir / f"mp_scr_chunk_{i:03d}.mp4"
            chunk_files.append(chunk_path)
            pct = 8.0 + (i / max(total_pieces, 1)) * 72.0
            lbl = "blank slate" if piece.get("kind") == "blank" else piece.get("part_label", "screen")
            report_progress(round(pct, 1), "slicing_screen", f"Rendering {lbl} clip {i + 1} of {total_pieces}...")
            sp = piece.get("screen_path")
            _render_multipart_chunk(
                chunk_path=chunk_path,
                piece=piece,
                scr_specs=scr_specs_by_path.get(sp) if sp else None,
                last_v_pts=last_v_pts_by_path.get(sp) if sp else None,
                out_fps_str=out_fps_str,
                enc_w=enc_w,
                enc_h=enc_h,
                v_encoder_args=v_encoder_args,
                bitrate_args=bitrate_args,
                enc_pix_fmt=enc_pix_fmt,
                gop_size=gop_size,
            )

        with open(concat_list_path, "w", encoding="utf-8") as f:
            for cp in chunk_files:
                f.write(f"file '{cp.resolve().as_posix()}'\n")

        if include_audio:
            report_progress(83.0, "screen_audio", "Rendering synced multi-part screen audio...")
            a_graph, uses_input = build_multipart_audio_graph(pieces, scr_specs_by_path, unique_audio_paths)
            audio_path = temp_dir / "mp_screen_audio.m4a"
            a_cmd = [FFMPEG_BIN, "-y", "-v", "error"]
            if uses_input:
                for ap in unique_audio_paths:
                    a_cmd.extend(["-i", str(ap)])
            audio_script_path = temp_dir / "mp_audio_graph.txt"
            audio_script_path.write_text(a_graph, encoding="utf-8")
            a_cmd.extend([
                "-filter_complex_script", str(audio_script_path),
                "-map", "[aout]",
                "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
                str(audio_path),
            ])
            subprocess.run(a_cmd, check=True)

        report_progress(92.0, "mux_screen", "Assembling synced multi-part screen MP4...")
        cmd_concat = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list_path),
        ]
        if include_audio and audio_path and audio_path.is_file():
            cmd_concat.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"])
        else:
            cmd_concat.extend(["-map", "0:v:0", "-an"])
        cmd_concat.extend([
            "-c", "copy",
            *_hvc1_tag_for(chunk_files[0] if chunk_files else None),
            "-movflags", "+faststart",
            str(out_p),
        ])
        subprocess.run(cmd_concat, check=True)
        report_progress(98.0, "finalizing_screen", "Multi-part screen video finalized!")
    finally:
        for cp in chunk_files:
            try:
                cp.unlink(missing_ok=True)
            except OSError:
                pass
        for extra in (audio_path, audio_script_path, concat_list_path):
            if extra:
                try:
                    extra.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            temp_dir.rmdir()
        except OSError:
            pass

    elapsed = round(time.time() - t0, 1)
    size_mb = round(out_p.stat().st_size / (1024 * 1024), 2) if out_p.is_file() else 0.0
    total_frames = sum(p["out_frames"] for p in pieces)
    total_dur = round(total_frames / out_fps, 3)

    report_progress(100.0, "complete", "Multi-part synced screen video ready!")
    return {
        "output_path": str(out_p),
        "size_mb": size_mb,
        "elapsed_sec": elapsed,
        "clips_count": len(pieces),
        "total_frames": total_frames,
        "duration": total_dur,
        "fps": round(out_fps, 3),
        "fps_str": out_fps_str,
        "fps_mode": mode,
        "resolution": f"{enc_w}x{enc_h}",
        "audio_included": include_audio,
        "has_source_audio": any(s.get("has_audio") for s in scr_specs_by_path.values()),
        "sync_offset_sec": 0.0,
        "pieces": pieces,
        "blank_pieces_count": sum(1 for p in pieces if p.get("kind") == "blank"),
        "screen_pieces_count": sum(1 for p in pieces if p.get("kind") == "screen"),
    }


def export_broll_deliverable(
    broll_clips: List[Dict[str, Any]],
    output_video: str,
    progress_callback: Optional[Callable[[float, str, str], None]] = None,
) -> Dict[str, Any]:
    """Trim and bundle all standalone `broll_only` clips into `{stem}_BROLL_{version}.mp4`."""
    def report_progress(pct: float, stage: str, detail: str):
        if progress_callback:
            try:
                progress_callback(float(pct), str(stage), str(detail))
            except Exception:
                pass

    if not broll_clips:
        raise ValueError("No B-roll clips configured in this project")

    out_p = Path(output_video).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    report_progress(5.0, "probing_broll", "Probing standalone B-roll clips...")

    resolved_clips: List[Dict[str, Any]] = []
    for clip in broll_clips:
        cp = Path(str(clip.get("path") or "")).resolve()
        if not cp.is_file():
            raise FileNotFoundError(f"Missing B-roll file: {cp}")
        sp = probe_media_specs(cp)
        raw_dur = float(sp.get("duration") or 0.0)
        t_s = max(0.0, float(clip.get("trim_start") or 0.0))
        t_e_val = clip.get("trim_end")
        t_e = raw_dur if (t_e_val is None or float(t_e_val) <= 0.0) else min(raw_dur, float(t_e_val))
        if t_e - t_s < 0.05:
            raise ValueError(f"B-roll clip '{cp.name}' duration after trim is < 0.05s")
        resolved_clips.append({
            "path": cp,
            "spec": sp,
            "trim_start": t_s,
            "trim_end": t_e,
            "trimmed": (t_s > 0.05) or (t_e < raw_dur - 0.05),
        })

    # Fast remux when single untrimmed MP4/MOV B-roll
    if (
        len(resolved_clips) == 1
        and not resolved_clips[0]["trimmed"]
        and resolved_clips[0]["path"].suffix.lower() in (".mp4", ".mov", ".m4v")
    ):
        c0 = resolved_clips[0]
        cmd_cp = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", str(c0["path"]),
            "-c", "copy", "-movflags", "+faststart",
            str(out_p),
        ]
        subprocess.run(cmd_cp, check=True)
        final_sp = probe_media_specs(out_p)
        report_progress(100.0, "complete", "Standalone B-roll MP4 exported!")
        return {
            "output_path": str(out_p),
            "size_mb": round(out_p.stat().st_size / (1024 * 1024), 2),
            "elapsed_sec": round(time.time() - t0, 1),
            "clips_count": 1,
            "duration": round(float(final_sp.get("duration") or 0.0), 3),
            "resolution": f"{final_sp.get('width')}x{final_sp.get('height')}",
            "fps": round(float(final_sp.get("fps") or 30.0), 3),
        }

    specs_list = [c["spec"] for c in resolved_clips]
    max_w = max(int(s.get("width") or 1920) for s in specs_list)
    max_h = max(int(s.get("height") or 1080) for s in specs_list)
    enc_w = (max_w // 2) * 2 or 2
    enc_h = (max_h // 2) * 2 or 2
    enc_fps = int(max(round(float(s.get("fps") or 30.0)) for s in specs_list) or 30)
    gop_size = str(max(1, enc_fps))
    is_10bit = any("10" in s.get("pix_fmt", "") or "p010" in s.get("pix_fmt", "") for s in specs_list)
    enc_pix_fmt = "p010le" if is_10bit else "yuv420p"
    enc_profile = "main10" if is_10bit else "main"
    any_audio = any(bool(s.get("has_audio")) for s in specs_list)

    max_br = max(int(s.get("bit_rate") or 0) for s in specs_list)
    if max_br >= 4_000_000:
        br_args = ["-b:v", str(max_br), "-maxrate", str(int(max_br * 1.25)), "-bufsize", str(int(max_br * 2.0))]
    else:
        br_args = ["-cq", "16"]

    v_encoder_args = [
        "-c:v", "hevc_nvenc", "-preset", "p5", "-tune", "uhq", "-profile:v", enc_profile,
        "-pix_fmt", enc_pix_fmt, *br_args, "-tag:v", "hvc1", "-g", gop_size,
    ]

    temp_dir = out_p.parent / f"tmp_broll_{int(time.time() * 1000)}_{os.getpid()}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    rendered: List[Path] = []
    concat_txt = temp_dir / "broll_concat.txt"

    try:
        for idx, c in enumerate(resolved_clips):
            pct = 15.0 + (idx / max(len(resolved_clips), 1)) * 75.0
            report_progress(round(pct, 1), "rendering_broll", f"Processing B-roll clip {idx + 1} of {len(resolved_clips)}...")
            part_p = temp_dir / f"broll_{idx:03d}.mp4"
            rendered.append(part_p)
            t_s = c["trim_start"]
            t_e = c["trim_end"]
            dur = max(0.05, t_e - t_s)
            pre_seek_args = ["-noaccurate_seek", "-copyts", "-ss", f"{max(0.0, t_s - 2.0):.6f}"] if t_s > 3.0 else []
            vf = (
                f"trim=start={t_s:.6f}:end={t_e:.6f},setpts=PTS-STARTPTS,"
                f"scale=w={enc_w}:h={enc_h}:force_original_aspect_ratio=decrease,"
                f"pad={enc_w}:{enc_h}:(ow-iw)/2:(oh-ih)/2:color=black,"
                f"setsar=1,fps={enc_fps},format={enc_pix_fmt}"
            )
            if any_audio:
                if c["spec"].get("has_audio"):
                    af = (
                        f"[0:a:0]atrim=start={t_s:.6f}:end={t_e:.6f},asetpts=PTS-STARTPTS,"
                        f"aresample=48000:async=1:first_pts=0,"
                        f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"apad=whole_dur={dur:.6f},atrim=start=0:end={dur:.6f}[aout]"
                    )
                    cmd_b = [
                        FFMPEG_BIN, "-y", "-v", "error", *pre_seek_args, "-i", str(c["path"]),
                        "-filter_complex", f"[0:v:0]{vf}[vout];{af}",
                        "-map", "[vout]", "-map", "[aout]",
                        *v_encoder_args, "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
                        str(part_p),
                    ]
                else:
                    cmd_b = [
                        FFMPEG_BIN, "-y", "-v", "error", *pre_seek_args, "-i", str(c["path"]),
                        "-f", "lavfi", "-i", f"anullsrc=r=48000:cl=stereo:d={dur:.6f}",
                        "-filter_complex", f"[0:v:0]{vf}[vout];[1:a]atrim=start=0:end={dur:.6f},aformat=sample_fmts=fltp:channel_layouts=stereo[aout]",
                        "-map", "[vout]", "-map", "[aout]",
                        *v_encoder_args, "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
                        str(part_p),
                    ]
            else:
                cmd_b = [
                    FFMPEG_BIN, "-y", "-v", "error", *pre_seek_args, "-i", str(c["path"]),
                    "-vf", vf, "-map", "0:v:0", "-an",
                    *v_encoder_args,
                    str(part_p),
                ]
            _run_with_encoder_fallback(cmd_b, v_encoder_args, br_args, enc_pix_fmt, gop_size)

        with open(concat_txt, "w", encoding="utf-8") as f:
            for rp in rendered:
                f.write(f"file '{rp.resolve().as_posix()}'\n")
        subprocess.run([
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c", "copy", *_hvc1_tag_for(rendered[0] if rendered else None), "-movflags", "+faststart",
            str(out_p),
        ], check=True)
    finally:
        for rp in rendered:
            try:
                rp.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            concat_txt.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            temp_dir.rmdir()
        except OSError:
            pass

    final_sp = probe_media_specs(out_p)
    report_progress(100.0, "complete", "B-roll bundle exported!")
    return {
        "output_path": str(out_p),
        "size_mb": round(out_p.stat().st_size / (1024 * 1024), 2),
        "elapsed_sec": round(time.time() - t0, 1),
        "clips_count": len(resolved_clips),
        "duration": round(float(final_sp.get("duration") or 0.0), 3),
        "resolution": f"{enc_w}x{enc_h}",
        "fps": enc_fps,
    }


def _format_srt_timestamp(sec: float) -> str:
    """Round total milliseconds first so ms=1000 overflow never occurs (INV-002)."""
    total_ms = int(round(max(0.0, float(sec)) * 1000))
    h, rem_ms = divmod(total_ms, 3_600_000)
    m, rem_ms = divmod(rem_ms, 60_000)
    s, ms = divmod(rem_ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def group_multipart_pieces_into_runs(pieces: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], bool]:
    """Collapse consecutive synced pieces with matching `part_index` into contiguous runs.

    Returns `(runs, is_chronological)`:
    - `is_chronological == True` when each `part_index` appears at most once in strictly
      ascending source order (includes reorders wholly within a single part). Uses `Part_XX_*` naming.
    - `is_chronological == False` when cross-part sentence moves split or reorder parts.
      Uses playback-ordered `Seq_XX_Part_YY_*` naming.
    """
    runs: List[Dict[str, Any]] = []
    for p in pieces:
        p_idx = int(p.get("part_index", 0))
        if not runs or runs[-1]["part_index"] != p_idx:
            runs.append({
                "run_index": len(runs),
                "sequence_index": len(runs) + 1,
                "part_index": p_idx,
                "part_number": p_idx + 1,
                "part_type": str(p.get("part_type") or "camera_only"),
                "part_label": str(p.get("part_label") or f"Part {p_idx + 1}"),
                "pieces": [p],
            })
        else:
            runs[-1]["pieces"].append(p)

    seen = [r["part_index"] for r in runs]
    is_chronological = (len(runs) == len(set(seen))) and (seen == sorted(seen))
    for r in runs:
        prefix = f"Part_{r['part_number']:02d}" if is_chronological else f"Seq_{r['sequence_index']:02d}_Part_{r['part_number']:02d}"
        r["naming_prefix"] = prefix
        r["out_frames"] = sum(int(x.get("out_frames") or 0) for x in r["pieces"])
        r["camera_frames"] = sum(int(x.get("camera_frames") or 0) for x in r["pieces"])
        r["timeline_start_sec"] = round(float(r["pieces"][0].get("timeline_start") or 0.0), 3)
        r["timeline_end_sec"] = round(float(r["pieces"][-1].get("timeline_end") or 0.0), 3)
        r["duration_sec"] = round(sum(float(x.get("duration") or 0.0) for x in r["pieces"]), 3)
    return runs, is_chronological


def _build_run_part_keeps(part_pieces: List[Dict[str, Any]], cam_true_fps: float) -> List[Dict[str, float]]:
    """Build local source-to-part keep intervals locked to each piece's exact camera frame count."""
    part_keeps: List[Dict[str, float]] = []
    fps = max(1.0, float(cam_true_fps or 30.0))
    for p in part_pieces:
        s = float(p.get("camera_start") or 0.0)
        cf = int(p.get("camera_frames") or 0)
        dur = (cf / fps) if cf > 0 else max(0.0, float(p.get("camera_end") or s) - s)
        if dur > 0.0:
            part_keeps.append({"start": s, "end": s + dur})
    return part_keeps


def export_part_srt(
    caption_cues: List[Dict[str, Any]],
    part_pieces: List[Dict[str, Any]],
    cam_true_fps: float,
) -> str:
    """Export a 00:00:00,000-based SRT file for a single exported part run."""
    from scriptcut.engine.caption_styler import map_source_to_timeline

    part_keeps = _build_run_part_keeps(part_pieces, cam_true_fps)
    if not part_keeps or not caption_cues:
        return ""

    part_total_dur = sum(k["end"] - k["start"] for k in part_keeps)

    def _in_part_keeps(t_mid: float) -> bool:
        return any((k["start"] - 1e-3) <= t_mid <= (k["end"] + 1e-3) for k in part_keeps)

    raw_cues: List[Tuple[float, float, str]] = []
    for cue in caption_cues:
        c_words = cue.get("words") or []
        if c_words:
            matched = [
                w for w in c_words
                if _in_part_keeps(0.5 * (float(w.get("start") or 0.0) + float(w.get("end") or 0.0)))
            ]
            if not matched:
                continue
            if len(matched) == len(c_words):
                text_out = str(cue.get("text") or "")
                src_s = float(cue.get("start") or matched[0]["start"])
                src_e = float(cue.get("end") or matched[-1]["end"])
            else:
                raw_txt = " ".join(str(w.get("word") or "") for w in matched).strip()
                orig_txt = str(cue.get("text") or "")
                text_out = raw_txt.upper() if orig_txt.isupper() else raw_txt
                src_s = float(matched[0].get("start") or 0.0)
                src_e = float(matched[-1].get("end") or src_s)
        else:
            src_s = float(cue.get("start") or 0.0)
            src_e = float(cue.get("end") or src_s)
            overlaps = any(min(src_e, k["end"]) > max(src_s, k["start"]) + 0.05 for k in part_keeps)
            if not overlaps:
                continue
            text_out = str(cue.get("text") or "")

        tl_start = max(0.0, min(part_total_dur, map_source_to_timeline(src_s, part_keeps)))
        tl_end = max(0.0, min(part_total_dur, map_source_to_timeline(src_e, part_keeps)))
        if tl_end > tl_start + 0.05:
            clean_lines = [ln.strip() for ln in text_out.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
            body = "\n".join(ln for ln in clean_lines if ln)
            if body:
                raw_cues.append((tl_start, tl_end, body))

    raw_cues.sort(key=lambda item: (item[0], item[1]))
    lines: List[str] = []
    for cue_num, (tl_start, tl_end, body) in enumerate(raw_cues, start=1):
        lines.append(str(cue_num))
        lines.append(f"{_format_srt_timestamp(tl_start)} --> {_format_srt_timestamp(tl_end)}")
        lines.append(body)
        lines.append("")

    return "\n".join(lines)


def _build_part_encoder_args(
    specs: Dict[str, Any],
    gop_fps: float,
    is_screen: bool = False,
) -> Tuple[List[str], List[str], str, str, int, int]:
    """Resolve native resolution (even-clamped), bit depth, GOP, and dynamic bitrate args."""
    src_w = int(specs.get("width") or 1920)
    src_h = int(specs.get("height") or 1080)
    enc_w = (src_w // 2) * 2 or 2
    enc_h = (src_h // 2) * 2 or 2

    src_pix = str(specs.get("pix_fmt") or "yuv420p")
    is_10bit = "10" in src_pix or "p010" in src_pix
    enc_pix_fmt = "p010le" if is_10bit else "yuv420p"
    enc_profile = "main10" if is_10bit else "main"
    gop_size = str(max(1, int(round(gop_fps or 30.0))))

    raw_br = int(specs.get("bit_rate") or 0)
    if is_screen:
        if raw_br >= 6_000_000:
            bitrate_args = [
                "-b:v", str(raw_br),
                "-maxrate", str(int(raw_br * 1.25)),
                "-bufsize", str(int(raw_br * 2.0)),
            ]
        else:
            bitrate_args = ["-cq", "16"]
    else:
        if raw_br > 0:
            bitrate_args = [
                "-b:v", str(raw_br),
                "-maxrate", str(int(raw_br * 1.25)),
                "-bufsize", str(int(raw_br * 2.0)),
            ]
        else:
            bitrate_args = ["-cq", "8"]

    v_encoder_args = [
        "-c:v", "hevc_nvenc",
        "-preset", "p5",
        "-tune", "uhq",
        "-profile:v", enc_profile,
        "-pix_fmt", enc_pix_fmt,
        *bitrate_args,
        "-tag:v", "hvc1",
        "-g", gop_size,
    ]
    return v_encoder_args, bitrate_args, enc_pix_fmt, gop_size, enc_w, enc_h


def _emit_solid_black_chunk(
    chunk_path: Path,
    out_frames: int,
    enc_w: int,
    enc_h: int,
    out_fps_str: str,
    enc_pix_fmt: str,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    gop_size: str,
) -> None:
    cmd_b = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=black:s={enc_w}x{enc_h}:r={out_fps_str}",
        "-frames:v", str(out_frames),
        "-vf", f"setsar=1,format={enc_pix_fmt}",
        "-an",
        *v_encoder_args,
        str(chunk_path),
    ]
    _run_with_encoder_fallback(cmd_b, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)


def _render_raw_camera_piece_chunk(
    chunk_path: Path,
    cam_path: Path,
    cam_start_sec: float,
    n_frames: int,
    src_specs: Dict[str, Any],
    enc_w: int,
    enc_h: int,
    enc_pix_fmt: str,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    gop_size: str,
) -> None:
    """Slice one exact frame-count camera chunk from `_RAW.mp4` with EOF frame-clone safety."""
    src_w = int(src_specs.get("width") or enc_w)
    src_h = int(src_specs.get("height") or enc_h)
    vf_steps: List[str] = []
    if src_w != enc_w or src_h != enc_h:
        vf_steps.extend([
            f"scale=w={enc_w}:h={enc_h}:force_original_aspect_ratio=decrease",
            f"pad={enc_w}:{enc_h}:(ow-iw)/2:(oh-ih)/2:color=black",
        ])
    vf_steps.extend([
        "tpad=stop=-1:stop_mode=clone",
        "setsar=1",
        "setpts=PTS-STARTPTS",
        f"format={enc_pix_fmt}",
    ])
    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-ss", f"{max(0.0, float(cam_start_sec)):.6f}",
        "-i", str(cam_path),
        "-frames:v", str(int(n_frames)),
        "-map", "0:v:0", "-an",
        "-vf", ",".join(vf_steps),
        "-avoid_negative_ts", "make_zero",
        *v_encoder_args,
        str(chunk_path),
    ]
    _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)


def _render_timed_source_piece_chunk(
    chunk_path: Path,
    source_path: Path,
    start_sec: float,
    end_sec: float,
    out_frames: int,
    out_fps: float,
    out_fps_str: str,
    src_specs: Dict[str, Any],
    last_v_pts: Optional[float],
    enc_w: int,
    enc_h: int,
    enc_pix_fmt: str,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    gop_size: str,
    trim_min: float = 0.0,
    trim_max: Optional[float] = None,
) -> None:
    """Render one frame-accurate chunk from an original Screen or Multi-Angle Camera source."""
    src_dur = float(src_specs.get("duration") or 0.0)
    t_min = max(0.0, float(trim_min or 0.0))
    if src_dur > 0.0 and trim_max is not None and trim_max > 0.0:
        t_max = min(src_dur, float(trim_max))
    elif trim_max is not None and trim_max > 0.0:
        t_max = float(trim_max)
    else:
        t_max = src_dur

    half_frame = 0.5 / max(out_fps, 1.0)
    if t_max <= t_min + 0.005 or end_sec <= t_min + 1e-3 or start_sec >= t_max - half_frame:
        _emit_solid_black_chunk(
            chunk_path, out_frames, enc_w, enc_h, out_fps_str, enc_pix_fmt, v_encoder_args, bitrate_args, gop_size
        )
        return

    pre_frames = 0
    if start_sec < t_min:
        pre_frames = min(out_frames, int(round((t_min - start_sec) * out_fps)))
        if pre_frames >= out_frames:
            _emit_solid_black_chunk(
                chunk_path, out_frames, enc_w, enc_h, out_fps_str, enc_pix_fmt, v_encoder_args, bitrate_args, gop_size
            )
            return
        eff_s = t_min
    else:
        eff_s = start_sec

    max_seek = (last_v_pts - 0.05) if (last_v_pts is not None and last_v_pts > 0.1) else eff_s
    seek_s = max(0.0, min(eff_s, max_seek))
    trim_s = max(t_min, eff_s - 0.0005)

    src_w = int(src_specs.get("width") or enc_w)
    src_h = int(src_specs.get("height") or enc_h)
    vf_parts: List[str] = []
    if src_w != enc_w or src_h != enc_h:
        vf_parts.extend([
            f"scale=w={enc_w}:h={enc_h}:force_original_aspect_ratio=decrease",
            f"pad={enc_w}:{enc_h}:(ow-iw)/2:(oh-ih)/2:color=black",
        ])
    vf_parts.extend([
        "setsar=1",
        f"trim=end={t_max:.6f}",
        "tpad=stop=-1:stop_mode=clone",
        f"fps={out_fps_str}:start_time={eff_s:.6f}",
        f"trim=start={trim_s:.6f}",
        "setpts=PTS-STARTPTS",
    ])
    if pre_frames > 0:
        vf_parts.append(f"tpad=start={pre_frames}:start_mode=add:color=black")
    vf_parts.append(f"format={enc_pix_fmt}")

    cmd = [
        FFMPEG_BIN, "-y", "-v", "error",
        "-noaccurate_seek", "-copyts",
        "-ss", f"{seek_s:.6f}",
        "-i", str(source_path),
        "-frames:v", str(int(out_frames)),
        "-map", "0:v:0", "-an",
        "-vf", ",".join(vf_parts),
        "-avoid_negative_ts", "make_zero",
        *v_encoder_args,
        str(chunk_path),
    ]
    _run_with_encoder_fallback(cmd, v_encoder_args, bitrate_args, enc_pix_fmt, gop_size)


def _render_run_dialogue_audio(
    audio_src_path: Path,
    audio_src_dur: float,
    segments: List[Tuple[float, float, float]],
    out_audio_path: Path,
    temp_dir: Path,
    run_tag: str,
    max_duration: Optional[float] = None,
) -> None:
    """Render one continuous AAC dialogue track for a run from the continuous studio master."""
    n = len(segments)
    parts: List[str] = []
    split_labels: List[str] = []
    if n > 1:
        parts.append(f"[0:a]asplit={n}" + "".join(f"[asrc_{i}]" for i in range(n)))
        split_labels = [f"[asrc_{i}]" for i in range(n)]
    else:
        split_labels = ["[0:a]"]

    out_labels: List[str] = []
    for i, (s, _e, target_dur) in enumerate(segments):
        src = split_labels[i]
        clamp_e = min(audio_src_dur, s + target_dur) if audio_src_dur > 0.0 else (s + target_dur)
        ov_dur = max(0.0, clamp_e - s)
        if ov_dur <= 0.002:
            parts.append(
                f"anullsrc=r=48000:cl=stereo:d={target_dur:.6f},"
                f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[ap_{i}]"
            )
            out_labels.append(f"[ap_{i}]")
            continue

        fade_d = min(FADE_SEC, ov_dur * 0.25)
        chain = (
            f"{src}atrim=start={s:.6f}:end={s + ov_dur:.6f},"
            f"asetpts=PTS-STARTPTS,"
            f"aresample=48000:async=1:first_pts=0,"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
        )
        if ov_dur >= 0.03 and fade_d > 0.0:
            chain += f",afade=t=in:ss=0:d={fade_d:.4f},afade=t=out:st={max(0.0, ov_dur - fade_d):.6f}:d={fade_d:.4f}"
        if target_dur > 0.001:
            chain += f",apad=whole_dur={target_dur:.6f},atrim=start=0:end={target_dur:.6f}"
        parts.append(chain + f"[ap_{i}]")
        out_labels.append(f"[ap_{i}]")

    parts.append("".join(out_labels) + f"concat=n={len(out_labels)}:v=0:a=1[aout]")
    script_path = temp_dir / f"{run_tag}_audio_graph.txt"
    script_path.write_text(";".join(parts), encoding="utf-8")
    try:
        subprocess.run([
            FFMPEG_BIN, "-y", "-v", "error",
            "-i", str(audio_src_path),
            "-filter_complex_script", str(script_path),
            "-map", "[aout]",
            *(["-t", str(max_duration)] if max_duration is not None else []),
            "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
            str(out_audio_path),
        ], check=True)
    finally:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass


def _mux_video_chunks_and_audio(
    chunk_files: List[Path],
    audio_path: Optional[Path],
    output_video: Path,
    temp_dir: Path,
    list_name: str,
) -> None:
    concat_txt = temp_dir / list_name
    with open(concat_txt, "w", encoding="utf-8") as f:
        for cp in chunk_files:
            f.write(f"file '{cp.resolve().as_posix()}'\n")
    try:
        cmd = [
            FFMPEG_BIN, "-y", "-v", "error",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_txt),
        ]
        if audio_path and audio_path.is_file():
            cmd.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"])
        else:
            cmd.extend(["-map", "0:v:0", "-an"])
        cmd.extend([
            "-c", "copy",
            *_hvc1_tag_for(chunk_files[0] if chunk_files else None),
            "-movflags", "+faststart",
            str(output_video),
        ])
        subprocess.run(cmd, check=True)
    finally:
        try:
            concat_txt.unlink(missing_ok=True)
        except OSError:
            pass


def _render_video_only_stream_chunks(
    pieces_specs: List[Dict[str, Any]],
    stream_role: str,
    temp_dir: Path,
    tag_prefix: str,
    out_fps: float,
    out_fps_str: str,
    src_path: Path,
    src_specs: Dict[str, Any],
    last_v_pts: Optional[float],
    enc_w: int,
    enc_h: int,
    enc_pix_fmt: str,
    v_encoder_args: List[str],
    bitrate_args: List[str],
    gop_size: str,
    is_raw_camera_direct: bool = False,
) -> List[Path]:
    """Render all video chunks for one part's deliverable stream (`Camera`, `Screen`, `Angle1`, or `Angle2`)."""
    chunk_files: List[Path] = []
    for idx, spec_item in enumerate(pieces_specs):
        cp = temp_dir / f"{tag_prefix}_{stream_role}_{idx:03d}.mp4"
        chunk_files.append(cp)
        if is_raw_camera_direct:
            _render_raw_camera_piece_chunk(
                chunk_path=cp,
                cam_path=src_path,
                cam_start_sec=spec_item["start_sec"],
                n_frames=spec_item["out_frames"],
                src_specs=src_specs,
                enc_w=enc_w,
                enc_h=enc_h,
                enc_pix_fmt=enc_pix_fmt,
                v_encoder_args=v_encoder_args,
                bitrate_args=bitrate_args,
                gop_size=gop_size,
            )
        else:
            _render_timed_source_piece_chunk(
                chunk_path=cp,
                source_path=src_path,
                start_sec=spec_item["start_sec"],
                end_sec=spec_item["end_sec"],
                out_frames=spec_item["out_frames"],
                out_fps=out_fps,
                out_fps_str=out_fps_str,
                src_specs=src_specs,
                last_v_pts=last_v_pts,
                enc_w=enc_w,
                enc_h=enc_h,
                enc_pix_fmt=enc_pix_fmt,
                v_encoder_args=v_encoder_args,
                bitrate_args=bitrate_args,
                gop_size=gop_size,
                trim_min=float(spec_item.get("trim_min") or 0.0),
                trim_max=spec_item.get("trim_max"),
            )
    return chunk_files


def assemble_multipart_parts_export(
    project: Any,
    parts_dir: str | Path,
    version_tag: str,
    enhance_audio: bool = True,
    audio_preset: str = "voice_punchy",
    is_source_audio_enhanced: bool = False,
    pre_mastered_wav: Optional[str] = None,
    include_camera: bool = True,
    include_screen: bool = True,
    include_broll: bool = True,
    fps_mode: Optional[str] = None,
    global_mute_override: Optional[bool] = None,
    progress_callback: Optional[Callable[[float, str, str], None]] = None,
) -> Dict[str, Any]:
    """Export every multi-part timeline segment strictly as per-part synced deliverables inside `parts_dir`.

    - Spoken runs preserve native camera/screen/angle resolutions, bitrates, and 1:1 frame lock
      without black blank gap slates or redundant monolithic combined files:
      * `camera_only`: `Part_XX_Camera_{version_tag}.mp4` + `Part_XX_{version_tag}.srt`
      * `paired`: `Part_XX_Camera_{version_tag}.mp4` + `Part_XX_Screen_{version_tag}.mp4` + `Part_XX_{version_tag}.srt`
      * `multi_angle`: `Part_XX_Angle1_{version_tag}.mp4` + `Part_XX_Angle2_{version_tag}.mp4` (both
        carrying synced mastered dialogue audio) + `Part_XX_{version_tag}.srt`
      * `broll_only`: `Part_NN_Broll_{version_tag}.mp4` per clip (numbered sequentially after spoken parts)
    - When cross-part sentence moves split/reorder parts, automatically names runs `Seq_XX_Part_YY_*`.
    """
    from scriptcut.engine.audio_mastering import master_source_audio
    from scriptcut.engine.caption_styler import map_source_to_timeline

    def report_progress(pct: float, stage: str, detail: str):
        if progress_callback:
            try:
                progress_callback(float(pct), str(stage), str(detail))
            except Exception:
                pass

    t_parts = list(getattr(project, "timeline_parts", []) or [])
    broll_clips = list(getattr(project, "broll_clips", []) or [])
    camera_video = str(getattr(project, "video_path", "") or "")
    cam_p = Path(camera_video).resolve() if camera_video else Path("")
    if not cam_p.is_file() or "_proxy" in cam_p.stem.lower():
        cand = None
        if getattr(project, "sources", None):
            for s in project.sources:
                if s and Path(s).is_file() and "_proxy" not in Path(s).stem.lower():
                    cand = s
                    break
        if not cand:
            for pt in t_parts:
                c = pt.get("camera_path") or pt.get("angle1_path")
                if c and Path(c).is_file() and "_proxy" not in Path(c).stem.lower():
                    cand = c
                    break
        if cand:
            cam_p = Path(cand).resolve()
            camera_video = str(cam_p)
    if not cam_p.is_file():
        raise FileNotFoundError(f"Primary camera RAW video not found: {camera_video}")

    keeps = project.compute_keep_segments()
    if not keeps:
        raise ValueError("No active spoken segments left to export")

    out_dir = Path(parts_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    report_progress(2.0, "probing", "Probing camera master, paired screens, and angle sources...")
    cam_specs = probe_media_specs(cam_p)
    cam_true_fps = float(cam_specs["fps"])
    cam_fps_str = cam_specs["fps_str"]
    cam_grid_fps = float(cam_specs["grid_fps"])

    f_mode = str(fps_mode or getattr(project, "companion_fps_mode", "match_camera") or "match_camera")
    if f_mode not in ("match_camera", "preserve_screen"):
        f_mode = "match_camera"

    pieces = compute_multipart_synced_plan(
        keep_segments=keeps,
        timeline_parts=t_parts,
        cam_grid_fps=cam_grid_fps,
        cam_true_fps=cam_true_fps,
        out_fps=cam_true_fps,
    )
    if not pieces:
        raise ValueError("No kept pieces are at least one frame long")

    if global_mute_override is not None:
        for pc in pieces:
            if pc.get("has_screen_footage"):
                pc["mute_audio"] = bool(global_mute_override)

    runs, is_chronological = group_multipart_pieces_into_runs(pieces)
    part_by_idx = {int(pt.get("part_index", i)): pt for i, pt in enumerate(t_parts)}

    # Validate needed screen & angle files upfront and cache probes / last-video-PTS
    source_specs_cache: Dict[str, Dict[str, Any]] = {str(cam_p): cam_specs}
    last_pts_cache: Dict[str, Optional[float]] = {}

    def _get_specs_and_pts(p_str: str) -> Tuple[Dict[str, Any], Optional[float]]:
        resolved = str(Path(p_str).resolve())
        if resolved not in source_specs_cache:
            source_specs_cache[resolved] = probe_media_specs(resolved)
        if resolved not in last_pts_cache:
            dur = float(source_specs_cache[resolved].get("duration") or 0.0)
            last_pts_cache[resolved] = _probe_last_video_pts(Path(resolved), dur)
        return source_specs_cache[resolved], last_pts_cache[resolved]

    for r in runs:
        owner = part_by_idx.get(r["part_index"], {})
        ptype = owner.get("part_type") or r["part_type"]
        if include_screen and ptype == "paired" and owner.get("screen_path"):
            sp = Path(owner["screen_path"]).resolve()
            if not sp.is_file():
                raise FileNotFoundError(f"Missing paired screen recording for Part {r['part_number']}: {sp}")
        if include_camera and ptype == "multi_angle":
            for ak in ("angle1_path", "angle2_path"):
                av = owner.get(ak)
                if av and Path(av).is_file():
                    continue
                act = str(owner.get("active_angle") or "angle1").lower()
                is_active = (ak == "angle1_path" and act == "angle1") or (ak == "angle2_path" and act == "angle2")
                if not is_active:
                    raise FileNotFoundError(f"Missing {ak} video for Multi-Angle Part {r['part_number']}: {av}")

    temp_dir = out_dir / f"tmp_parts_{int(time.time() * 1000)}_{os.getpid()}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    cleanup_paths: List[Path] = []

    # Continuous pre-mastered dialogue audio (INV-013: master once across full RAW source)
    dialogue_audio_src: Optional[Path] = None
    dialogue_audio_dur = 0.0
    if include_camera:
        if enhance_audio and not is_source_audio_enhanced:
            if pre_mastered_wav and Path(pre_mastered_wav).is_file():
                dialogue_audio_src = Path(pre_mastered_wav).resolve()
                report_progress(10.0, "audio_mastering", "Using continuous studio mastered WAV across all parts...")
            elif cam_specs.get("has_audio"):
                master_tmp = temp_dir / "continuous_studio_master.wav"
                cleanup_paths.append(master_tmp)
                report_progress(5.0, "audio_mastering", f"Mastering continuous studio dialogue ({audio_preset})...")
                master_source_audio(str(cam_p), str(master_tmp), preset=audio_preset)
                dialogue_audio_src = master_tmp
        elif cam_specs.get("has_audio"):
            dialogue_audio_src = cam_p
        if dialogue_audio_src and dialogue_audio_src.is_file():
            a_sp = probe_media_specs(dialogue_audio_src) if dialogue_audio_src != cam_p else cam_specs
            dialogue_audio_dur = float(a_sp.get("audio_duration") or a_sp.get("duration") or cam_specs.get("duration") or 0.0)

    # Precompute non-deleted ordered words and removed intervals per part
    if hasattr(project, "ordered_words"):
        ordered_active_words = [w for w in project.ordered_words() if not w.get("is_deleted")]
    else:
        ordered_active_words = sorted([w for w in (getattr(project, "words", []) or []) if not w.get("is_deleted")], key=lambda x: x["start"])
    caption_cues = list(getattr(project, "caption_cues", []) or [])
    cuts = project.compute_cut_intervals()
    cam_v_args, cam_br_args, cam_pix_fmt, cam_gop, cam_enc_w, cam_enc_h = _build_part_encoder_args(
        cam_specs, gop_fps=cam_true_fps, is_screen=False
    )

    exported_parts: List[Dict[str, Any]] = []
    exported_broll_parts: List[Dict[str, Any]] = []
    exported_files_flat: List[Dict[str, Any]] = []
    primary_video_path: Optional[str] = None

    broll_ready = [b for b in broll_clips if include_broll and b.get("path") and Path(b["path"]).is_file()]
    total_work_units = max(1, len(runs) + len(broll_ready))

    try:
        for r_idx, run in enumerate(runs):
            part_idx = run["part_index"]
            owner = part_by_idx.get(part_idx, {})
            ptype = str(owner.get("part_type") or run["part_type"] or "camera_only")
            prefix = run["naming_prefix"]
            run_pieces = run["pieces"]
            base_pct = 12.0 + (r_idx / total_work_units) * 76.0
            report_progress(round(base_pct, 1), f"exporting_part_{r_idx + 1}", f"Exporting {prefix} ({ptype})...")

            run_part_keeps = _build_run_part_keeps(run_pieces, cam_true_fps)
            part_dur_exact = sum(int(x["camera_frames"]) for x in run_pieces) / cam_true_fps

            # Render shared continuous dialogue AAC for this spoken run (used by Camera or BOTH Angle1 & Angle2)
            run_audio_aac: Optional[Path] = None
            if include_camera and dialogue_audio_src and dialogue_audio_src.is_file():
                audio_segs = [
                    (
                        float(p["camera_start"]),
                        float(p["camera_start"]) + int(p["camera_frames"]) / cam_true_fps,
                        int(p["camera_frames"]) / cam_true_fps,
                    )
                    for p in run_pieces
                ]
                run_audio_aac = temp_dir / f"{prefix}_dialogue.m4a"
                cleanup_paths.append(run_audio_aac)
                _render_run_dialogue_audio(
                    audio_src_path=dialogue_audio_src,
                    audio_src_dur=dialogue_audio_dur,
                    segments=audio_segs,
                    out_audio_path=run_audio_aac,
                    temp_dir=temp_dir,
                    run_tag=prefix,
                )

            part_files_info: Dict[str, Any] = {}

            # 1) Camera / Multi-Angle Video Exports
            if include_camera:
                if ptype == "multi_angle":
                    active_ang = str(owner.get("active_angle") or "angle1").lower()
                    for angle_key, role_label, out_suffix in (
                        ("angle1", "Angle 1", f"{prefix}_Angle1_{version_tag}.mp4"),
                        ("angle2", "Angle 2", f"{prefix}_Angle2_{version_tag}.mp4"),
                    ):
                        raw_ang_path = owner.get(f"{angle_key}_path")
                        use_orig_angle = bool(raw_ang_path and Path(raw_ang_path).is_file())
                        out_ang_p = out_dir / out_suffix

                        if use_orig_angle:
                            ang_path = Path(raw_ang_path).resolve()
                            ang_specs, ang_last_pts = _get_specs_and_pts(str(ang_path))
                            av_args, abr_args, apix, agop, a_w, a_h = _build_part_encoder_args(
                                ang_specs, gop_fps=cam_true_fps, is_screen=False
                            )
                            ang_trim_max = float(ang_specs.get("duration") or 0.0)
                            ang_piece_specs = []
                            for p in run_pieces:
                                cf = int(p["camera_frames"])
                                dur_c = cf / cam_true_fps
                                ma = _multi_angle_exact_spans(owner, float(p["camera_start"]), float(p["camera_start"]) + dur_c)
                                s_ang = float(ma[f"{angle_key}_start_sec"]) if ma else 0.0
                                ang_piece_specs.append({
                                    "start_sec": s_ang,
                                    "end_sec": s_ang + dur_c,
                                    "out_frames": cf,
                                    "trim_min": 0.0,
                                    "trim_max": ang_trim_max,
                                })
                            chunks = _render_video_only_stream_chunks(
                                pieces_specs=ang_piece_specs,
                                stream_role=angle_key,
                                temp_dir=temp_dir,
                                tag_prefix=prefix,
                                out_fps=cam_true_fps,
                                out_fps_str=cam_fps_str,
                                src_path=ang_path,
                                src_specs=ang_specs,
                                last_v_pts=ang_last_pts,
                                enc_w=a_w,
                                enc_h=a_h,
                                enc_pix_fmt=apix,
                                v_encoder_args=av_args,
                                bitrate_args=abr_args,
                                gop_size=agop,
                                is_raw_camera_direct=False,
                            )
                        else:
                            # Fallback when original active angle file is offline: slice RAW directly
                            a_w, a_h = cam_enc_w, cam_enc_h
                            ang_piece_specs = [
                                {
                                    "start_sec": float(p["camera_start"]),
                                    "end_sec": float(p["camera_start"]) + int(p["camera_frames"]) / cam_true_fps,
                                    "out_frames": int(p["camera_frames"]),
                                }
                                for p in run_pieces
                            ]
                            chunks = _render_video_only_stream_chunks(
                                pieces_specs=ang_piece_specs,
                                stream_role=angle_key,
                                temp_dir=temp_dir,
                                tag_prefix=prefix,
                                out_fps=cam_true_fps,
                                out_fps_str=cam_fps_str,
                                src_path=cam_p,
                                src_specs=cam_specs,
                                last_v_pts=None,
                                enc_w=cam_enc_w,
                                enc_h=cam_enc_h,
                                enc_pix_fmt=cam_pix_fmt,
                                v_encoder_args=cam_v_args,
                                bitrate_args=cam_br_args,
                                gop_size=cam_gop,
                                is_raw_camera_direct=True,
                            )

                        cleanup_paths.extend(chunks)
                        _mux_video_chunks_and_audio(
                            chunk_files=chunks,
                            audio_path=run_audio_aac,
                            output_video=out_ang_p,
                            temp_dir=temp_dir,
                            list_name=f"{prefix}_{angle_key}_chunks.txt",
                        )
                        out_ang_sp = probe_media_specs(out_ang_p, use_cache=False)
                        ang_meta = {
                            "filename": out_ang_p.name,
                            "path": str(out_ang_p),
                            "size_mb": round(out_ang_p.stat().st_size / (1024 * 1024), 2),
                            "resolution": f"{a_w}x{a_h}",
                            "fps": round(float(out_ang_sp.get("fps") or cam_true_fps), 3),
                            "total_frames": run["camera_frames"],
                            "duration_sec": round(part_dur_exact, 3),
                            "is_active_angle": (angle_key == active_ang),
                            "audio_included": bool(run_audio_aac and run_audio_aac.is_file()),
                        }
                        part_files_info[angle_key] = ang_meta
                        exported_files_flat.append({
                            "kind": angle_key,
                            "label": f"{prefix} • {role_label}{' (Primary)' if angle_key == active_ang else ''}",
                            "part_index": part_idx,
                            "sequence_index": run["sequence_index"],
                            "filename": out_ang_p.name,
                            "file_path": str(out_ang_p),
                            **ang_meta,
                        })
                        if primary_video_path is None and angle_key == active_ang:
                            primary_video_path = str(out_ang_p)
                        elif primary_video_path is None and angle_key == "angle1":
                            primary_video_path = str(out_ang_p)
                else:
                    # camera_only OR paired -> export {prefix}_Camera_{version_tag}.mp4
                    out_cam_p = out_dir / f"{prefix}_Camera_{version_tag}.mp4"
                    cam_piece_specs = [
                        {
                            "start_sec": float(p["camera_start"]),
                            "end_sec": float(p["camera_start"]) + int(p["camera_frames"]) / cam_true_fps,
                            "out_frames": int(p["camera_frames"]),
                        }
                        for p in run_pieces
                    ]
                    cam_chunks = _render_video_only_stream_chunks(
                        pieces_specs=cam_piece_specs,
                        stream_role="cam",
                        temp_dir=temp_dir,
                        tag_prefix=prefix,
                        out_fps=cam_true_fps,
                        out_fps_str=cam_fps_str,
                        src_path=cam_p,
                        src_specs=cam_specs,
                        last_v_pts=None,
                        enc_w=cam_enc_w,
                        enc_h=cam_enc_h,
                        enc_pix_fmt=cam_pix_fmt,
                        v_encoder_args=cam_v_args,
                        bitrate_args=cam_br_args,
                        gop_size=cam_gop,
                        is_raw_camera_direct=True,
                    )
                    cleanup_paths.extend(cam_chunks)
                    _mux_video_chunks_and_audio(
                        chunk_files=cam_chunks,
                        audio_path=run_audio_aac,
                        output_video=out_cam_p,
                        temp_dir=temp_dir,
                        list_name=f"{prefix}_cam_chunks.txt",
                    )
                    out_cam_sp = probe_media_specs(out_cam_p, use_cache=False)
                    cam_meta = {
                        "filename": out_cam_p.name,
                        "path": str(out_cam_p),
                        "size_mb": round(out_cam_p.stat().st_size / (1024 * 1024), 2),
                        "resolution": f"{cam_enc_w}x{cam_enc_h}",
                        "fps": round(float(out_cam_sp.get("fps") or cam_true_fps), 3),
                        "total_frames": run["camera_frames"],
                        "duration_sec": round(part_dur_exact, 3),
                        "audio_included": bool(run_audio_aac and run_audio_aac.is_file()),
                    }
                    part_files_info["camera"] = cam_meta
                    exported_files_flat.append({
                        "kind": "camera",
                        "label": f"{prefix} • Camera",
                        "part_index": part_idx,
                        "sequence_index": run["sequence_index"],
                        "filename": out_cam_p.name,
                        "file_path": str(out_cam_p),
                        **cam_meta,
                    })
                    if primary_video_path is None:
                        primary_video_path = str(out_cam_p)

            # 2) Paired Screen Recording Export (at THAT part's own native screen resolution)
            if include_screen and ptype == "paired" and owner.get("screen_path"):
                scr_p = Path(owner["screen_path"]).resolve()
                scr_specs, scr_last_pts = _get_specs_and_pts(str(scr_p))
                if f_mode == "preserve_screen" and float(scr_specs.get("fps") or 0.0) >= 1.0:
                    scr_fps = float(scr_specs["fps"])
                    scr_fps_str = scr_specs["fps_str"]
                else:
                    scr_fps = cam_true_fps
                    scr_fps_str = cam_fps_str
                same_scr_rate = abs(scr_fps - cam_true_fps) < 1e-4

                sv_args, sbr_args, spix, sgop, s_w, s_h = _build_part_encoder_args(
                    scr_specs, gop_fps=scr_fps, is_screen=True
                )

                # Compute cumulative frame deadlines on screen clock for this run
                scr_piece_objs: List[Dict[str, Any]] = []
                scr_piece_specs: List[Dict[str, Any]] = []
                cum_cam_f = 0
                cum_scr_f = 0
                for p in run_pieces:
                    cf = int(p["camera_frames"])
                    cum_cam_f += cf
                    if same_scr_rate:
                        sf = cf
                        cum_scr_f += sf
                    else:
                        target_scr_f = int(round((cum_cam_f / cam_true_fps) * scr_fps))
                        sf = max(1, target_scr_f - cum_scr_f)
                        cum_scr_f += sf
                    scr_s = float(p["screen_start"])
                    scr_dur_piece = sf / scr_fps
                    scr_e = scr_s + scr_dur_piece
                    trim_min_s = float(p.get("scr_trim_start") or 0.0)
                    trim_max_s = float(p.get("scr_trim_end") or 0.0)
                    p_obj = dict(p)
                    p_obj["out_frames"] = sf
                    p_obj["out_fps"] = scr_fps
                    p_obj["screen_end"] = round(scr_e, 6)
                    p_obj["mute_audio"] = (
                        bool(global_mute_override) if global_mute_override is not None else bool(p.get("mute_audio", True))
                    )
                    scr_piece_objs.append(p_obj)
                    scr_piece_specs.append({
                        "start_sec": scr_s,
                        "end_sec": scr_e,
                        "out_frames": sf,
                        "trim_min": trim_min_s,
                        "trim_max": trim_max_s if trim_max_s > 0.0 else None,
                    })

                scr_chunks = _render_video_only_stream_chunks(
                    pieces_specs=scr_piece_specs,
                    stream_role="scr",
                    temp_dir=temp_dir,
                    tag_prefix=prefix,
                    out_fps=scr_fps,
                    out_fps_str=scr_fps_str,
                    src_path=scr_p,
                    src_specs=scr_specs,
                    last_v_pts=scr_last_pts,
                    enc_w=s_w,
                    enc_h=s_h,
                    enc_pix_fmt=spix,
                    v_encoder_args=sv_args,
                    bitrate_args=sbr_args,
                    gop_size=sgop,
                    is_raw_camera_direct=False,
                )
                cleanup_paths.extend(scr_chunks)

                scr_audio_aac: Optional[Path] = None
                want_scr_audio = any(not x.get("mute_audio", True) for x in scr_piece_objs) and bool(scr_specs.get("has_audio"))
                if want_scr_audio:
                    sp_map = {str(scr_p): scr_specs}
                    a_graph, uses_input = build_multipart_audio_graph(scr_piece_objs, sp_map, [str(scr_p)])
                    scr_audio_aac = temp_dir / f"{prefix}_scr_audio.m4a"
                    scr_a_script = temp_dir / f"{prefix}_scr_audio.txt"
                    cleanup_paths.extend([scr_audio_aac, scr_a_script])
                    scr_a_script.write_text(a_graph, encoding="utf-8")
                    a_cmd = [FFMPEG_BIN, "-y", "-v", "error"]
                    if uses_input:
                        a_cmd.extend(["-i", str(scr_p)])
                    a_cmd.extend([
                        "-filter_complex_script", str(scr_a_script),
                        "-map", "[aout]",
                        "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2",
                        str(scr_audio_aac),
                    ])
                    subprocess.run(a_cmd, check=True)

                out_scr_p = out_dir / f"{prefix}_Screen_{version_tag}.mp4"
                _mux_video_chunks_and_audio(
                    chunk_files=scr_chunks,
                    audio_path=scr_audio_aac,
                    output_video=out_scr_p,
                    temp_dir=temp_dir,
                    list_name=f"{prefix}_scr_chunks.txt",
                )
                scr_total_frames = sum(int(x["out_frames"]) for x in scr_piece_specs)
                scr_meta = {
                    "filename": out_scr_p.name,
                    "path": str(out_scr_p),
                    "size_mb": round(out_scr_p.stat().st_size / (1024 * 1024), 2),
                    "resolution": f"{s_w}x{s_h}",
                    "fps": round(scr_fps, 3),
                    "fps_str": scr_fps_str,
                    "total_frames": scr_total_frames,
                    "duration_sec": round(scr_total_frames / scr_fps, 3),
                    "audio_included": bool(scr_audio_aac and scr_audio_aac.is_file()),
                }
                part_files_info["screen"] = scr_meta
                exported_files_flat.append({
                    "kind": "screen",
                    "label": f"{prefix} • Screen",
                    "part_index": part_idx,
                    "sequence_index": run["sequence_index"],
                    "filename": out_scr_p.name,
                    "file_path": str(out_scr_p),
                    **scr_meta,
                })
                if primary_video_path is None:
                    primary_video_path = str(out_scr_p)

            # 3) Per-Part 00:00-Based SRT (only for runs that exported at least one video deliverable)
            if not part_files_info:
                continue
            part_srt_text = export_part_srt(caption_cues, run_pieces, cam_true_fps)
            out_part_srt_p = out_dir / f"{prefix}_{version_tag}.srt"
            out_part_srt_p.write_text(part_srt_text, encoding="utf-8")
            part_files_info["srt"] = {
                "filename": out_part_srt_p.name,
                "path": str(out_part_srt_p),
            }
            exported_files_flat.append({
                "kind": "srt",
                "label": f"{prefix} • Subtitles (SRT)",
                "part_index": part_idx,
                "sequence_index": run["sequence_index"],
                "filename": out_part_srt_p.name,
                "file_path": str(out_part_srt_p),
                "size_mb": round(out_part_srt_p.stat().st_size / (1024 * 1024), 4),
                "duration_sec": round(part_dur_exact, 3),
            })

            # 4) Map active kept words & cut spans onto BOTH part-local (00:00) and cumulative timelines
            part_kept_items = []
            local_tl_cursor = 0.0
            for p_local_i, p in enumerate(run_pieces):
                dur_c = int(p["camera_frames"]) / cam_true_fps
                seg_item = {
                    "piece_index": p_local_i + 1,
                    "camera_start_sec": round(float(p["camera_start"]), 3),
                    "camera_end_sec": round(float(p["camera_end"]), 3),
                    "screen_start_sec": round(float(p["screen_start"]), 3) if p.get("screen_start") is not None else None,
                    "screen_end_sec": round(float(p["screen_end"]), 3) if p.get("screen_end") is not None else None,
                    "part_local_start_sec": round(local_tl_cursor, 3),
                    "part_local_end_sec": round(local_tl_cursor + dur_c, 3),
                    "timeline_start_sec": round(float(p.get("timeline_start") or 0.0), 3),
                    "timeline_end_sec": round(float(p.get("timeline_end") or 0.0), 3),
                    "duration_sec": round(dur_c, 3),
                    "frames": int(p["camera_frames"]),
                }
                ma = _multi_angle_span_info(owner, float(p["camera_start"]), float(p["camera_start"]) + dur_c)
                if ma is not None:
                    seg_item["multi_angle"] = ma
                part_kept_items.append(seg_item)
                local_tl_cursor += dur_c

            part_words_out = []
            seen_wids = set()
            run_tl_offset = float(run["timeline_start_sec"])
            for w in ordered_active_words:
                wid = w.get("id")
                if wid in seen_wids:
                    continue
                ws = float(w.get("start") or 0.0)
                we = float(w.get("end") or ws)
                wmid = 0.5 * (ws + we)
                matched_k = next(
                    (k for k in run_part_keeps if k["start"] <= wmid <= k["end"]),
                    next((k for k in run_part_keeps if (k["start"] - 1e-3) <= wmid <= (k["end"] + 1e-3)), None),
                )
                if matched_k is None:
                    continue
                seen_wids.add(wid)
                loc_s = max(0.0, min(part_dur_exact, map_source_to_timeline(ws, run_part_keeps)))
                loc_e = max(loc_s, min(part_dur_exact, map_source_to_timeline(we, run_part_keeps)))
                part_words_out.append({
                    "id": wid,
                    "word": w.get("word", ""),
                    "source_start_sec": round(ws, 3),
                    "source_end_sec": round(we, 3),
                    "part_local_start_sec": round(loc_s, 3),
                    "part_local_end_sec": round(loc_e, 3),
                    "cumulative_start_sec": round(run_tl_offset + loc_s, 3),
                    "cumulative_end_sec": round(run_tl_offset + loc_e, 3),
                })

            raw_p_start = float(owner.get("raw_start") or 0.0)
            raw_p_end = float(owner.get("raw_end") or 0.0)
            part_removed = []
            for c in cuts:
                cs, ce = float(c["start"]), float(c["end"])
                mid = 0.5 * (cs + ce)
                if raw_p_start <= mid <= raw_p_end:
                    rm_d = {
                        "camera_start_sec": round(cs, 3),
                        "camera_end_sec": round(ce, 3),
                        "duration_sec": round(max(0.0, ce - cs), 3),
                    }
                    if ptype == "paired" and owner.get("screen_path"):
                        s_base = float(owner.get("scr_trim_start") or 0.0) + float(owner.get("sync_offset_sec") or 0.0)
                        rm_d["screen_start_sec"] = round(s_base + (cs - raw_p_start), 3)
                        rm_d["screen_end_sec"] = round(rm_d["screen_start_sec"] + max(0.0, ce - cs), 3)
                    ma_rm = _multi_angle_span_info(owner, cs, ce)
                    if ma_rm is not None:
                        rm_d["multi_angle"] = ma_rm
                    part_removed.append(rm_d)

            exported_parts.append({
                "sequence_index": run["sequence_index"],
                "part_index": part_idx,
                "part_number": run["part_number"],
                "part_type": ptype,
                "part_label": run["part_label"],
                "naming_prefix": prefix,
                "timeline_start_sec": run["timeline_start_sec"],
                "timeline_end_sec": run["timeline_end_sec"],
                "duration_sec": round(part_dur_exact, 3),
                "total_frames": run["camera_frames"],
                "fps": round(cam_true_fps, 3),
                "fps_str": cam_fps_str,
                "raw_source_span_sec": {"start": round(raw_p_start, 3), "end": round(raw_p_end, 3)},
                "files": part_files_info,
                "kept_segments": part_kept_items,
                "removed_intervals": part_removed,
                "words": part_words_out,
            })

        # 5) Individual Trimmed Standalone B-Roll Exports (numbered sequentially after spoken parts)
        spoken_count = len(t_parts)
        for b_idx, bclip in enumerate(broll_ready):
            part_num = spoken_count + b_idx + 1
            b_prefix = f"Part_{part_num:02d}"
            out_broll_p = out_dir / f"{b_prefix}_Broll_{version_tag}.mp4"
            b_pct = 12.0 + ((len(runs) + b_idx) / total_work_units) * 76.0
            report_progress(round(b_pct, 1), "exporting_broll", f"Exporting {b_prefix} B-roll ({bclip.get('label', bclip.get('filename', ''))})...")
            b_res = export_broll_deliverable(broll_clips=[bclip], output_video=str(out_broll_p))
            b_entry = {
                "part_number": part_num,
                "broll_index": b_idx,
                "id": bclip.get("id"),
                "label": bclip.get("label") or f"B-Roll {b_idx + 1}",
                "source_path": bclip.get("path"),
                "trim_start_sec": float(bclip.get("trim_start") or 0.0),
                "trim_end_sec": float(bclip.get("trim_end") or b_res["duration"]),
                "filename": out_broll_p.name,
                "path": str(out_broll_p),
                "size_mb": b_res["size_mb"],
                "duration_sec": b_res["duration"],
                "resolution": b_res["resolution"],
                "fps": b_res["fps"],
            }
            exported_broll_parts.append(b_entry)
            exported_files_flat.append({
                "kind": "broll",
                "label": f"{b_prefix} • B-Roll ({b_entry['label']})",
                "part_index": part_num - 1,
                "sequence_index": len(exported_parts) + b_idx + 1,
                "filename": out_broll_p.name,
                "file_path": str(out_broll_p),
                "size_mb": b_res["size_mb"],
                "duration_sec": b_res["duration"],
                "resolution": b_res["resolution"],
                "fps": b_res["fps"],
            })
            if primary_video_path is None:
                primary_video_path = str(out_broll_p)
    finally:
        for cp in cleanup_paths:
            try:
                cp.unlink(missing_ok=True)
            except OSError:
                pass
        if temp_dir.exists():
            for leftover in list(temp_dir.iterdir()):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                temp_dir.rmdir()
            except OSError:
                pass

    elapsed = round(time.time() - t0, 1)
    video_items = [x for x in exported_files_flat if x["kind"] != "srt"]
    total_size_mb = round(sum(float(x.get("size_mb") or 0.0) for x in video_items), 2)
    screen_exported_count = sum(1 for x in exported_files_flat if x["kind"] == "screen")
    angle_exported_count = sum(1 for x in exported_files_flat if x["kind"] in ("angle1", "angle2"))
    camera_exported_count = sum(1 for x in exported_files_flat if x["kind"] == "camera")
    broll_exported_count = len(exported_broll_parts)
    edited_total_dur = round(sum(p["duration_sec"] for p in exported_parts), 3)

    report_progress(99.0, "finalizing", "All multi-part deliverables rendered & synced!")
    return {
        "parts_dir": str(out_dir),
        "version_tag": version_tag,
        "naming_mode": "part" if is_chronological else "sequence",
        "is_chronological": is_chronological,
        "elapsed_sec": elapsed,
        "size_mb": total_size_mb,
        "duration": edited_total_dur,
        "clips_count": len(pieces),
        "primary_video_path": primary_video_path,
        "exported_parts": exported_parts,
        "exported_broll_parts": exported_broll_parts,
        "exported_files": exported_files_flat,
        "camera_exported_count": camera_exported_count,
        "screen_exported_count": screen_exported_count,
        "angle_exported_count": angle_exported_count,
        "broll_exported_count": broll_exported_count,
        "audio_enhanced": enhance_audio,
    }
