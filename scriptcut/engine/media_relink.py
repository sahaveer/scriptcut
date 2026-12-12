"""
Smart Media Relink Engine for ScriptCut Studio.

Locates, validates, and relinks missing or proxy videos to RAW camera footage
even when filenames differ due to iPhone, Telegram, or Windows import naming quirks.
Uses duration matching, filename digit analysis, and audio cross-correlation.
"""
from __future__ import annotations

import copy
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from scriptcut.engine.companion_sync import probe_media_specs

logger = logging.getLogger(__name__)

DEFAULT_SCAN_DIRS: List[Path] = []  # the free app only relinks media it issued itself

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".m4v", ".webm"}


def get_default_scan_directories(
    workspace_uploads: Optional[Path] = None,
    project_dir: Optional[Path] = None,
    input_project_dir: Optional[Path] = None,
) -> List[Path]:
    dirs: List[Path] = []
    for priority_dir in (input_project_dir, project_dir):
        if priority_dir:
            try:
                pd = Path(priority_dir).resolve()
                if pd.is_dir() and pd not in dirs:
                    dirs.append(pd)
            except Exception:
                pass
    for d in DEFAULT_SCAN_DIRS:
        try:
            if d.is_dir() and d not in dirs:
                dirs.append(d)
        except Exception:
            pass
    if workspace_uploads:
        try:
            wu = Path(workspace_uploads).resolve()
            if wu.is_dir() and wu not in dirs:
                dirs.append(wu)
        except Exception:
            pass
    return dirs


def _extract_digits(name: str) -> set[str]:
    """Extract digit sequences >= 2 chars, e.g. '4821' from 'IMG_4821.MOV'."""
    return set(re.findall(r"\d{2,}", name))


def find_candidates_for_media(
    target_filename: Optional[str] = None,
    target_duration: float = 0.0,
    current_path: Optional[str] = None,
    scan_dirs: Optional[List[str | Path]] = None,
    workspace_uploads: Optional[Path] = None,
    project_dir: Optional[str | Path] = None,
    input_project_dir: Optional[str | Path] = None,
    max_duration_diff: float = 20.0,
    check_audio: bool = True,
) -> List[Dict[str, Any]]:
    """Scan candidate directories for raw video files matching the target duration and name.

    Returns ranked list of candidate files with match score (0-100), duration difference,
    resolution, file size, and recommended flag.
    """
    resolved_dirs: List[Path] = []
    proj_p = Path(project_dir).resolve() if (project_dir and str(project_dir).strip()) else None
    input_proj_p = Path(input_project_dir).resolve() if (input_project_dir and str(input_project_dir).strip()) else None
    priority_dirs = {p for p in (proj_p, input_proj_p) if p is not None}

    if scan_dirs:
        for sd in scan_dirs:
            p = Path(sd).resolve()
            if p.is_dir() and p not in resolved_dirs:
                resolved_dirs.append(p)
    else:
        resolved_dirs = get_default_scan_directories(workspace_uploads, proj_p, input_proj_p)

    curr_p = Path(current_path).resolve() if (current_path and str(current_path).strip()) else None
    target_name = (target_filename or (curr_p.name if curr_p else "")).strip()
    target_stem = Path(target_name).stem.lower() if target_name else ""
    target_digits = _extract_digits(target_name) if target_name else set()

    found_files: List[Path] = []
    seen_files: set[Path] = set()
    for d in resolved_dirs:
        try:
            for item in d.glob("*"):
                if item.is_file() and item.suffix.lower() in VIDEO_EXTS:
                    res_item = item.resolve()
                    if res_item in seen_files:
                        continue
                    # Skip the exact same file path if it already exists
                    if curr_p and res_item == curr_p:
                        continue
                    # Skip hidden / temp / partial files
                    if item.name.startswith(".") or item.name.startswith("temp_") or ".encoding.tmp" in item.name:
                        continue
                    seen_files.add(res_item)
                    found_files.append(item)
        except Exception as exc:
            logger.warning("Error scanning dir %s: %s", d, exc)

    candidates: List[Dict[str, Any]] = []

    for f in found_files:
        try:
            spec = probe_media_specs(str(f), use_cache=True)
            cand_dur = float(spec.get("duration") or 0.0)
            if cand_dur <= 0.05:
                continue

            dur_diff = abs(cand_dur - target_duration) if target_duration > 0 else 999.0
            if target_duration > 0 and dur_diff > max_duration_diff:
                continue

            cand_name = f.name
            cand_stem = f.stem.lower()
            cand_digits = _extract_digits(cand_name)

            # --- Scoring Algorithm ---
            score = 0.0

            # 1. Duration Proximity (Max 60 pts)
            if target_duration > 0:
                if dur_diff <= 0.05:
                    score += 60.0
                elif dur_diff <= 0.25:
                    score += 50.0
                elif dur_diff <= 0.75:
                    score += 40.0
                elif dur_diff <= 1.50:
                    score += 30.0
                elif dur_diff <= 3.00:
                    score += 18.0
                elif dur_diff <= 7.00:
                    score += 8.0
            else:
                score += 20.0

            # 2. Filename Analysis (Max 30 pts)
            if target_name:
                if cand_name.lower() == target_name.lower():
                    score += 30.0
                elif target_stem and (target_stem in cand_stem or cand_stem in target_stem):
                    score += 20.0
                elif target_digits and (target_digits & cand_digits):
                    # Common iPhone number overlap (e.g. 4821)
                    score += 15.0

            # 3. Master Resolution Quality (Max 10 pts)
            w = int(spec.get("width") or 0)
            h = int(spec.get("height") or 0)
            if w >= 2160 or h >= 2160:  # 4K master
                score += 10.0
            elif w >= 1920 or h >= 1920:  # 1080p master
                score += 7.0

            # 4. Project Folder Locality (Saved directly in project input or .drift directory: +15 pts)
            if priority_dirs and f.parent.resolve() in priority_dirs:
                score += 15.0

            score = min(100.0, max(0.0, score))

            audio_match_info = None

            # 4. Audio Cross-Correlation (Boost to 99% if speech waveform matches)
            if check_audio and curr_p and curr_p.is_file() and dur_diff <= 2.0 and score >= 40.0:
                try:
                    from scriptcut.engine.audio_sync import align_two_audio_tracks
                    sync_res = align_two_audio_tracks(str(curr_p), str(f), max_align_sec=45.0)
                    conf = float(sync_res.get("confidence") or 0.0)
                    offset = float(sync_res.get("offset_sec") or 0.0)
                    if conf >= 0.82 and abs(offset) <= 0.25:
                        score = max(score, 99.0)
                        audio_match_info = {
                            "confidence": round(conf, 3),
                            "offset_sec": round(offset, 4),
                            "method": sync_res.get("method", "waveform"),
                        }
                except Exception as exc:
                    logger.debug("Audio correlation skipped for %s: %s", f.name, exc)

            candidates.append({
                "path": str(f.resolve()),
                "filename": cand_name,
                "duration": round(cand_dur, 3),
                "duration_diff": round(dur_diff, 3) if target_duration > 0 else 0.0,
                "width": w,
                "height": h,
                "fps": float(spec.get("fps") or 30.0),
                "size_mb": float(spec.get("size_mb") or round(f.stat().st_size / (1024 * 1024), 1)),
                "has_audio": bool(spec.get("has_audio")),
                "score": round(score, 1),
                "audio_match": audio_match_info,
                "is_recommended": False,
            })
        except Exception as exc:
            logger.warning("Error probing candidate file %s: %s", f, exc)

    # Sort: highest score first, then smallest duration diff
    candidates.sort(key=lambda c: (-c["score"], c["duration_diff"]))

    # Flag top candidate as recommended if score is high enough
    if candidates and candidates[0]["score"] >= 60.0:
        candidates[0]["is_recommended"] = True

    return candidates
