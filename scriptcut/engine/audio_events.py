"""Audio truth for the transcript: energy envelope, voice regions, events, word re-anchoring.

Shared by transcription (word re-anchoring), cut geometry (quiet-point snapping)
and Transcript Zoom (waveform lanes). Silero VAD comes from faster-whisper's
bundled onnx model: no torch, no new dependency.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

FRAME_SEC = 0.01          # 10 ms hop
WINDOW = 320              # 20 ms window at 16 kHz
HOP = 160
SR = 16000
PAUSE_MIN = 0.25
EVENT_MIN = 0.15          # breath / untranscribed minimum
LONG_WORD = 0.8
IN_SILENCE_VOICED = 0.15  # a word less voiced than this sits in silence...
IN_SILENCE_LOUD = 0.20    # ...and also has fewer loud (above-threshold) frames than this
MAX_REANCHOR_MOVE = 1.5   # never move a word further than this
WORD_COVER_TOL = 0.15
ONSET_LOOKBACK = 0.10     # refine Silero onsets backwards on energy

Region = Tuple[float, float]

# Multi-clip RAWs: each camera clip's audio is slightly shorter than its video, so the joined
# audio track has small timestamp gaps (35 ms after clip 1, 80 ms in total on the 2026-11-03 shoot).
# Plain decoding glues the samples together and drifts EARLY vs the picture; players and the
# export follow the timestamps. Every decode that feeds word timing must fill those gaps.
TIMESTAMP_FAITHFUL_AF = "aresample=async=1:min_hard_comp=0.001:first_pts=0"
CACHE_VERSION = "ts1"  # bump when decoding changes so cached envelopes and voice regions rebuild


def _ffmpeg() -> str:
    root = Path(__file__).resolve().parent.parent
    for d in (root / "runtime" / "bin", root / "bin", root.parent / "bin", root.parent.parent / "bin"):
        exe = d / "ffmpeg.exe"
        if exe.is_file():
            return str(exe)
    return shutil.which("ffmpeg") or "ffmpeg"


def decode_samples(media_path: str, start: Optional[float] = None, end: Optional[float] = None) -> Optional[np.ndarray]:
    """16 kHz mono float32 samples of the media (or a slice); None if it can't be decoded."""
    cmd = [_ffmpeg(), "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0.0, start):.3f}"]
    cmd += ["-i", str(media_path)]
    if start is not None and end is not None:
        cmd += ["-t", f"{max(0.0, end - max(0.0, start)):.3f}"]
    cmd += ["-vn", "-af", TIMESTAMP_FAITHFUL_AF, "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        logger.warning("Could not decode audio from %s: %s", media_path, exc)
        return None
    if not out:
        return None
    return np.frombuffer(out, np.int16).astype(np.float32) / 32768.0


def envelope_from_samples(samples: np.ndarray, sr: int = SR) -> np.ndarray:
    """dB per 10 ms hop (20 ms window). Frame i covers [i*0.01, i*0.01 + 0.02)."""
    if sr != SR:
        raise ValueError("envelope expects 16 kHz samples")
    if len(samples) < WINDOW:
        return np.zeros(0, dtype=np.float32)
    n = (len(samples) - WINDOW) // HOP + 1
    frames = np.lib.stride_tricks.sliding_window_view(samples[: (n - 1) * HOP + WINDOW], WINDOW)[::HOP]
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=-1) + 1e-12)
    return (20.0 * np.log10(rms + 1e-9)).astype(np.float32)


def load_envelope(media_path: str, cache_path: Optional[Path] = None) -> Optional[np.ndarray]:
    """Envelope of the whole media, cached as .npy (+ .json with size/mtime of the media)."""
    media = Path(media_path)
    try:
        stat = media.stat()
    except OSError:
        return None
    key = {"size": stat.st_size, "mtime": stat.st_mtime, "decode": CACHE_VERSION}
    meta = Path(str(cache_path) + ".json") if cache_path else None
    if cache_path and Path(cache_path).is_file() and meta and meta.is_file():
        try:
            if json.loads(meta.read_text(encoding="utf-8")) == key:
                return np.load(cache_path)
        except (OSError, ValueError):
            pass
    samples = decode_samples(str(media))
    if samples is None:
        return None
    db = envelope_from_samples(samples)
    if cache_path:
        try:
            np.save(cache_path, db)
            Path(str(cache_path) + ".json").write_text(json.dumps(key), encoding="utf-8")
        except OSError as exc:
            logger.warning("Could not cache envelope at %s: %s", cache_path, exc)
    return db


def speech_threshold(db: np.ndarray) -> float:
    if db is None or len(db) == 0:
        return -32.0
    noise_floor = float(np.percentile(db, 20))
    return min(-32.0, max(noise_floor + 10.0, -42.0))


def _refine_onset(db: Optional[np.ndarray], t: float, thr: float) -> float:
    """Silero onsets are frame-coarse; step back over contiguous above-threshold energy."""
    if db is None or len(db) == 0:
        return t
    i = int(round(t / FRAME_SEC))
    lo = max(0, i - int(round(ONSET_LOOKBACK / FRAME_SEC)))
    while i - 1 >= lo and i - 1 < len(db) and db[i - 1] >= thr:
        i -= 1
    return round(i * FRAME_SEC, 3)


def voice_regions_from_samples(samples: np.ndarray, sr: int, offset: float) -> List[Region]:
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    opts = VadOptions(threshold=0.5, min_speech_duration_ms=150, min_silence_duration_ms=100, speech_pad_ms=0)
    stamps = get_speech_timestamps(np.ascontiguousarray(samples, dtype=np.float32), opts, sampling_rate=sr)
    return [(round(offset + s["start"] / sr, 3), round(offset + s["end"] / sr, 3)) for s in stamps]


def voice_regions(media_path: str, start: float, end: float) -> List[Region]:
    samples = decode_samples(media_path, start, end)
    if samples is None:
        return []
    return voice_regions_from_samples(samples, SR, max(0.0, start))


_VOICE: Dict[Tuple[str, int, float], List[Region]] = {}
_VOICE_RUNNING: set = set()


def _media_key(media_path: str) -> Optional[Tuple[str, int, float]]:
    try:
        st = Path(media_path).stat()
    except OSError:
        return None
    return (str(Path(media_path).resolve()), st.st_size, st.st_mtime)


def full_voice_regions(media_path: str, cache_path: Optional[Path] = None,
                       background: bool = True) -> Optional[List[Region]]:
    """Silero voice regions of the whole media, cached in memory and as JSON next to the project.
    With background=True a cache miss starts a worker thread and returns None until it's ready."""
    key = _media_key(media_path)
    if key is None:
        return None
    if key in _VOICE:
        return _VOICE[key]
    if cache_path and Path(cache_path).is_file():
        try:
            data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            if data.get("size") == key[1] and data.get("mtime") == key[2] and data.get("decode") == CACHE_VERSION:
                _VOICE[key] = [tuple(r) for r in data["regions"]]
                return _VOICE[key]
        except (OSError, ValueError, KeyError):
            pass

    def compute():
        try:
            samples = decode_samples(media_path)
            regions = voice_regions_from_samples(samples, SR, 0.0) if samples is not None else []
            _VOICE[key] = regions
            if cache_path:
                Path(cache_path).write_text(json.dumps({"size": key[1], "mtime": key[2], "decode": CACHE_VERSION, "regions": regions}),
                                            encoding="utf-8")
        except Exception as exc:  # never let a background analysis crash the server
            logger.warning("Voice detection failed for %s: %s", media_path, exc)
        finally:
            _VOICE_RUNNING.discard(key)

    if not background:
        compute()
        return _VOICE.get(key)
    if key not in _VOICE_RUNNING:
        import threading
        _VOICE_RUNNING.add(key)
        threading.Thread(target=compute, daemon=True, name="voice-regions").start()
    return None


def quietest_point(db: Optional[np.ndarray], t: float, window: float, lo: float, hi: float) -> float:
    """Time (frame centre) of the quietest 10 ms frame in [max(t-window, lo), min(t+window, hi)]."""
    a, b = max(t - window, lo), min(t + window, hi)
    if db is None or len(db) == 0 or b < a:
        return t
    # frame centre = i*0.01 + 0.01 (20 ms window)
    i0 = max(0, int(np.ceil((a - 0.01) / FRAME_SEC - 1e-9)))
    i1 = min(len(db) - 1, int(np.floor((b - 0.01) / FRAME_SEC + 1e-9)))
    if i1 < i0:
        return t
    seg = db[i0: i1 + 1]
    best = float(seg.min())
    cands = [i0 + k for k, v in enumerate(seg) if v <= best + 1e-6]
    pick = min(cands, key=lambda i: abs(i * FRAME_SEC + 0.01 - t))
    return round(pick * FRAME_SEC + 0.01, 3)


def _overlap(a0: float, a1: float, regions: Sequence[Region]) -> float:
    return sum(max(0.0, min(a1, r1) - max(a0, r0)) for r0, r1 in regions)


def _runs(mask: np.ndarray, first_frame: int, min_frames: int) -> List[Region]:
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if j - i >= min_frames:
                out.append((round((first_frame + i) * FRAME_SEC, 3), round((first_frame + j) * FRAME_SEC, 3)))
            i = j
        else:
            i += 1
    return out


def find_events(db: Optional[np.ndarray], voice: Sequence[Region], words: List[Dict[str, Any]],
                start: float, end: float) -> List[Dict[str, Any]]:
    """Pauses, breaths (energy without voice or word), untranscribed speech (voice without word), long words."""
    events: List[Dict[str, Any]] = []
    in_range = [w for w in words if w["end"] > start and w["start"] < end]
    for w in in_range:
        if w["end"] - w["start"] > LONG_WORD:
            events.append({"kind": "long_word", "start": w["start"], "end": w["end"], "word_id": w["id"]})
    if db is None or len(db) == 0:
        return events
    thr = speech_threshold(db)
    f0 = max(0, int(start / FRAME_SEC))
    f1 = min(len(db), int(np.ceil(end / FRAME_SEC)))
    if f1 <= f0:
        return events
    times = (np.arange(f0, f1) * FRAME_SEC) + 0.01
    loud = db[f0:f1] >= thr
    voiced = np.zeros(f1 - f0, bool)
    for r0, r1 in voice:
        voiced |= (times >= r0) & (times < r1)
    covered = np.zeros(f1 - f0, bool)
    covered_tol = np.zeros(f1 - f0, bool)
    for w in words:
        covered |= (times >= w["start"]) & (times < w["end"])
        covered_tol |= (times >= w["start"] - WORD_COVER_TOL) & (times < w["end"] + WORD_COVER_TOL)
    min_ev = int(round(EVENT_MIN / FRAME_SEC))
    for a, b in _runs(~loud, f0, int(round(PAUSE_MIN / FRAME_SEC))):
        events.append({"kind": "pause", "start": a, "end": b})
    for a, b in _runs(loud & ~voiced & ~covered, f0, min_ev):
        events.append({"kind": "breath", "start": a, "end": b})
    for a, b in _runs(voiced & ~covered_tol, f0, min_ev):
        events.append({"kind": "untranscribed", "start": a, "end": b})
    events.sort(key=lambda e: (e["start"], e["kind"]))
    return events


def _loud_fraction(db: Optional[np.ndarray], start: float, end: float, thr: float) -> float:
    if db is None or len(db) == 0:
        return 1.0  # no audio truth: never move
    f0, f1 = max(0, int(start / FRAME_SEC)), min(len(db), max(int(start / FRAME_SEC) + 1, int(end / FRAME_SEC)))
    seg = db[f0:f1]
    return float((seg >= thr).mean()) if len(seg) else 1.0


def reanchor_words(words: List[Dict[str, Any]], db: Optional[np.ndarray], voice: Sequence[Region]) -> List[int]:
    """Move words Whisper placed in silence onto the speech. Mutates words; returns moved ids."""
    if not voice:
        return []
    thr = speech_threshold(db) if db is not None and len(db) else -32.0
    order = sorted(range(len(words)), key=lambda k: (words[k]["start"], words[k]["end"]))
    moved: List[int] = []
    for pos, k in enumerate(order):
        w = words[k]
        nxt = words[order[pos + 1]] if pos + 1 < len(order) else None
        dur = w["end"] - w["start"]
        if dur <= 0:
            continue
        frac = _overlap(w["start"], w["end"], voice) / dur
        if frac < IN_SILENCE_VOICED and _loud_fraction(db, w["start"], w["end"], thr) < IN_SILENCE_LOUD:
            # Silero misses short/quiet words, so a word is only "in silence" when the energy agrees.
            onsets = [r0 for r0, r1 in voice if r0 >= w["start"] - 1e-6]
            if not onsets or min(onsets) - w["start"] > MAX_REANCHOR_MOVE:
                continue
            onset = _refine_onset(db, min(onsets), thr)
            if nxt is not None and onset >= nxt["end"] - 0.04:
                continue
            new_start = onset
            new_end = new_start + dur
            if nxt is not None and new_end > nxt["start"]:
                # The word was said together with the next one: share the span.
                share = min(dur, 0.25, max(0.04, (nxt["end"] - new_start) / 2.0))
                new_end = new_start + share
                nxt["start"] = round(max(nxt["start"], new_end), 3)
            w["start"], w["end"] = round(new_start, 3), round(max(new_end, new_start + 0.04), 3)
            moved.append(w["id"])
            continue
        # Start sits on breath / silence while voice begins inside the word: start at the voice onset.
        inside = [r0 for r0, r1 in voice if w["start"] < r0 < w["end"] - 0.04]
        starts_voiced = any(r0 <= w["start"] < r1 for r0, r1 in voice)
        if inside and not starts_voiced:
            onset = _refine_onset(db, min(inside), thr)
            if onset > w["start"] + 0.02:
                w["start"] = round(onset, 3)
                moved.append(w["id"])

        # End sits on breath / silence while voice ends inside the word: end at the voice offset.
        inside_ends = [r1 for r0, r1 in voice if w["start"] + 0.04 < r1 < w["end"]]
        ends_voiced = any(r0 <= w["end"] < r1 for r0, r1 in voice)
        if inside_ends and not ends_voiced:
            offset = max(inside_ends)
            if w["end"] > offset + 0.04 and offset >= w["start"] + 0.04:
                w["end"] = round(offset + 0.02, 3)
                moved.append(w["id"])
    return moved
