"""Audio waveform cross-correlation alignment for 2-Camera Multi-Angle sync.

Computes exact relative time offset (`offset_sec = t_angle2 - t_angle1`) between two
camera recordings of the same scene using:
1. Coarse 200 Hz (5 ms hop) overlap-normalized energy envelope FFT cross-correlation
   across the full tracks (immune to mic phase/polarity differences and distance EQ).
2. Fine 1000 Hz (1 ms hop) envelope parabolic peak refinement + optional 16 kHz direct
   waveform ZNCC verification over a high-energy overlapping slice.
3. Aligned downsampled peak waveforms for visual verification in the UI.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from scriptcut.engine.audio_events import SR, decode_samples
from scriptcut.engine.companion_sync import probe_media_specs

logger = logging.getLogger(__name__)


def _envelope_series(samples: np.ndarray, win: int, hop: int) -> np.ndarray:
    """Zero-baseline log-compressed RMS energy envelope."""
    if len(samples) < win:
        return np.zeros(0, dtype=np.float64)
    n = (len(samples) - win) // hop + 1
    frames = np.lib.stride_tricks.sliding_window_view(
        samples[: (n - 1) * hop + win], win
    )[::hop]
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=-1) + 1e-12)
    scale = max(1e-6, float(np.percentile(rms, 95)))
    feat = np.log1p((rms / scale) * 15.0)
    floor = float(np.percentile(feat, 15))
    cleaned = np.maximum(0.0, feat - floor)
    if float(np.max(cleaned)) <= 1e-7:
        # Constant-level or tonal fallback without floor collapse
        return feat
    return cleaned


def _parabolic_peak(arr: np.ndarray, idx: int) -> float:
    """Sub-sample parabolic interpolation around argmax index `idx`."""
    if idx <= 0 or idx >= len(arr) - 1:
        return float(idx)
    y0 = float(arr[idx - 1])
    y1 = float(arr[idx])
    y2 = float(arr[idx + 1])
    denom = y0 - 2.0 * y1 + y2
    if abs(denom) < 1e-12:
        return float(idx)
    delta = 0.5 * (y0 - y2) / denom
    delta = max(-0.5, min(0.5, delta))
    return float(idx) + delta


def _valid_sliding_ncc(needle: np.ndarray, haystack: np.ndarray) -> Tuple[np.ndarray, float]:
    """Compute exact normalized cross-correlation sliding `needle` inside `haystack`.

    Returns `(scores, best_idx_sub)` where `scores[k]` measures normalized dot product
    of `needle` aligned to `haystack[k : k + len(needle)]`.
    """
    m = len(needle)
    n = len(haystack)
    if m < 8 or n < m:
        return np.zeros(0, dtype=np.float64), 0.0

    fft_len = 1 << (m + n - 1).bit_length()
    cc = np.fft.irfft(
        np.fft.rfft(haystack.astype(np.float64), n=fft_len)
        * np.conj(np.fft.rfft(needle.astype(np.float64), n=fft_len)),
        n=fft_len,
    )
    max_k = n - m + 1
    dots = cc[:max_k]

    n_energy = float(np.sum(needle.astype(np.float64) ** 2))
    h_sq = np.concatenate(([0.0], np.cumsum(haystack.astype(np.float64) ** 2)))
    h_energy = h_sq[m : m + max_k] - h_sq[:max_k]
    denom = np.sqrt(np.maximum(0.0, n_energy * h_energy) + 1e-12)
    scores = np.clip(dots / denom, -1.0, 1.0)
    idx = int(np.argmax(scores))
    return scores, _parabolic_peak(scores, idx)


def _downsample_peaks(samples: np.ndarray, t_start: float, t_end: float, bins: int = 120) -> List[float]:
    """Normalized 0..1 peak amplitudes over `[t_start, t_end]` for UI waveform rendering."""
    if bins <= 0 or t_end <= t_start or len(samples) == 0:
        return [0.0] * max(0, bins)
    i0 = max(0, int(round(t_start * SR)))
    i1 = min(len(samples), int(round(t_end * SR)))
    if i1 <= i0:
        return [0.0] * bins
    seg = np.abs(samples[i0:i1].astype(np.float32))
    edges = np.linspace(0, len(seg), bins + 1, dtype=int)
    peaks = np.array(
        [float(np.max(seg[edges[k] : max(edges[k] + 1, edges[k + 1])])) for k in range(bins)],
        dtype=np.float32,
    )
    max_p = float(np.max(peaks))
    if max_p > 1e-6:
        peaks = peaks / max_p
    return [round(float(v), 3) for v in peaks]


def _pick_active_overlap_slice(
    s1: np.ndarray,
    ov_start: float,
    ov_end: float,
    window_sec: float = 24.0,
) -> Tuple[float, float]:
    """Select up to `window_sec` inside `[ov_start, ov_end]` with highest speech energy."""
    ov_dur = ov_end - ov_start
    if ov_dur <= window_sec:
        return ov_start, ov_end
    hop_samples = int(0.5 * SR)
    win_samples = int(window_sec * SR)
    i0 = max(0, int(round(ov_start * SR)))
    i1 = min(len(s1), int(round(ov_end * SR)))
    if i1 - i0 <= win_samples:
        return ov_start, ov_end
    seg = s1[i0:i1].astype(np.float64) ** 2
    best_e = -1.0
    best_pos = i0
    for pos in range(0, len(seg) - win_samples + 1, hop_samples):
        e = float(np.sum(seg[pos : pos + win_samples]))
        if e > best_e:
            best_e = e
            best_pos = i0 + pos
    s_t = best_pos / SR
    return s_t, min(ov_end, s_t + window_sec)


def align_two_audio_tracks(
    angle1_path: str | Path,
    angle2_path: str | Path,
    max_align_sec: Optional[float] = 900.0,
) -> Dict[str, Any]:
    """Find exact lag `offset_sec` (`t_angle2 = t_angle1 + offset_sec`) between 2 cameras.

    Raises `FileNotFoundError` if either video does not exist, and `ValueError` if either
    track lacks decodable or non-silent audio.
    """
    p1 = Path(str(angle1_path).strip().strip('"').strip("'")).resolve()
    p2 = Path(str(angle2_path).strip().strip('"').strip("'")).resolve()
    if not p1.is_file():
        raise FileNotFoundError(f"Angle 1 video not found: {angle1_path}")
    if not p2.is_file():
        raise FileNotFoundError(f"Angle 2 video not found: {angle2_path}")

    spec1 = probe_media_specs(p1, use_cache=False)
    spec2 = probe_media_specs(p2, use_cache=False)
    dur1 = float(spec1.get("duration") or 0.0)
    dur2 = float(spec2.get("duration") or 0.0)
    if dur1 <= 0.1 or dur2 <= 0.1:
        raise ValueError("Both camera files must be valid readable videos.")
    if not spec1.get("has_audio") or not spec2.get("has_audio"):
        raise ValueError(
            "Both camera angles must contain an audio track for automatic waveform sync."
        )

    decode_end1 = min(dur1, max_align_sec) if (max_align_sec and dur1 > max_align_sec) else None
    decode_end2 = min(dur2, max_align_sec) if (max_align_sec and dur2 > max_align_sec) else None

    s1 = decode_samples(str(p1), start=0.0 if decode_end1 else None, end=decode_end1)
    s2 = decode_samples(str(p2), start=0.0 if decode_end2 else None, end=decode_end2)
    if s1 is None or len(s1) < 1600 or s2 is None or len(s2) < 1600:
        raise ValueError("Could not decode usable audio streams from both camera tracks.")

    if float(np.max(np.abs(s1))) < 1e-5 or float(np.max(np.abs(s2))) < 1e-5:
        raise ValueError("One or both camera audio tracks are silent; align timestamps manually.")

    s1 = s1 - float(np.mean(s1))
    s2 = s2 - float(np.mean(s2))

    # Stage 1: Coarse 200 Hz (5 ms hop) overlap-normalized energy correlation
    coarse_win, coarse_hop = 160, 80
    env_sr = float(SR) / coarse_hop  # 200 Hz
    e1 = _envelope_series(s1, coarse_win, coarse_hop)
    e2 = _envelope_series(s2, coarse_win, coarse_hop)
    m, n = len(e1), len(e2)
    if m < 40 or n < 40:
        raise ValueError("Camera clips are too short for automatic audio waveform sync.")

    fft_len = 1 << (m + n - 1).bit_length()
    cc = np.fft.irfft(np.fft.rfft(e2, n=fft_len) * np.conj(np.fft.rfft(e1, n=fft_len)), n=fft_len)

    min_short = min(m, n)
    min_ov = max(min(min_short, 40), int(0.20 * min_short))
    lags = np.arange(-(m - min_ov), (n - min_ov) + 1)

    i_s = np.maximum(0, -lags)
    i_e = np.minimum(m, n - lags)
    j_s = np.maximum(lags, 0)
    j_e = np.minimum(n, m + lags)

    cc_vals = cc[lags % fft_len]
    px = np.concatenate(([0.0], np.cumsum(e1 * e1)))
    py = np.concatenate(([0.0], np.cumsum(e2 * e2)))
    sx = np.concatenate(([0.0], np.cumsum(e1)))
    sy = np.concatenate(([0.0], np.cumsum(e2)))
    e1_ov = px[i_e] - px[i_s]
    e2_ov = py[j_e] - py[j_s]
    s1_ov = sx[i_e] - sx[i_s]
    s2_ov = sy[j_e] - sy[j_s]
    ov_len = np.maximum(1, i_e - i_s).astype(np.float64)

    total_e1 = max(1e-9, float(px[-1]))
    total_e2 = max(1e-9, float(py[-1]))
    valid_energy = (e1_ov >= 0.015 * total_e1) & (e2_ov >= 0.015 * total_e2)

    cov = cc_vals - (s1_ov * s2_ov) / ov_len
    var1 = np.maximum(0.0, e1_ov - (s1_ov * s1_ov) / ov_len)
    var2 = np.maximum(0.0, e2_ov - (s2_ov * s2_ov) / ov_len)
    scores = np.where(valid_energy, cov / np.sqrt(var1 * var2 + 1e-12), 0.0)

    best_idx = int(np.argmax(scores))
    best_coarse_score = float(scores[best_idx])
    best_lag_frames = int(lags[best_idx])
    coarse_lag_sec = best_lag_frames / env_sr

    # Measure peak distinctiveness outside +/- 0.50s main envelope lobe
    guard_frames = int(round(0.50 * env_sr))
    outside_mask = np.abs(lags - best_lag_frames) > guard_frames
    second_best = float(np.max(scores[outside_mask])) if np.any(outside_mask) else 0.0

    # Stage 2: Fine 1000 Hz (1 ms hop) envelope + 16 kHz direct waveform verification
    max_t1 = len(s1) / SR
    max_t2 = len(s2) / SR
    ov_s = max(0.0, -coarse_lag_sec) + 0.15
    ov_e = min(max_t1, max_t2 - coarse_lag_sec) - 0.15
    if ov_e - ov_s < 1.0:
        ov_s = max(0.0, -coarse_lag_sec)
        ov_e = min(max_t1, max_t2 - coarse_lag_sec)

    final_offset = coarse_lag_sec
    fine_method = "envelope_200hz"
    fine_peak_score = best_coarse_score

    if ov_e - ov_s >= 0.8:
        slice1_s, slice1_e = _pick_active_overlap_slice(s1, ov_s, ov_e, window_sec=24.0)
        search_pad = 0.75
        slice2_s = max(0.0, slice1_s + coarse_lag_sec - search_pad)
        slice2_e = min(max_t2, slice1_e + coarse_lag_sec + search_pad)

        # Ensure haystack slice2 safely spans >= needle slice1
        i1_0, i1_1 = max(0, int(round(slice1_s * SR))), min(len(s1), int(round(slice1_e * SR)))
        i2_0, i2_1 = max(0, int(round(slice2_s * SR))), min(len(s2), int(round(slice2_e * SR)))
        seg1 = s1[i1_0:i1_1]
        seg2 = s2[i2_0:i2_1]

        actual_t1_0 = i1_0 / SR
        actual_t2_0 = i2_0 / SR

        if len(seg2) > len(seg1) + 640 and len(seg1) >= 3200:
            fine_win, fine_hop = 240, 16
            fine_sr = float(SR) / fine_hop  # 1000 Hz
            fe1 = _envelope_series(seg1, fine_win, fine_hop)
            fe2 = _envelope_series(seg2, fine_win, fine_hop)
            f_scores, f_idx_sub = _valid_sliding_ncc(fe1, fe2)
            if len(f_scores) > 0:
                env_fine_offset = (actual_t2_0 + f_idx_sub / fine_sr) - actual_t1_0
                final_offset = env_fine_offset
                fine_method = "envelope_1khz"
                fine_peak_score = max(best_coarse_score, float(np.max(f_scores)))

                # Tight 16 kHz direct waveform refinement around +/- 0.12s of 1 kHz peak
                w_pad = 0.12
                w2_s = max(0.0, actual_t1_0 + env_fine_offset - w_pad)
                w2_e = min(max_t2, (i1_1 / SR) + env_fine_offset + w_pad)
                j2_0, j2_1 = max(0, int(round(w2_s * SR))), min(len(s2), int(round(w2_e * SR)))
                wseg2 = s2[j2_0:j2_1]
                w_t2_0 = j2_0 / SR

                if len(wseg2) > len(seg1) + 32:
                    # First-difference pre-emphasis emphasizes consonants & transients for sharp phase lock
                    d1 = np.diff(seg1, prepend=seg1[0])
                    d2 = np.diff(wseg2, prepend=wseg2[0])
                    w_scores, w_idx_sub = _valid_sliding_ncc(d1, d2)
                    if len(w_scores) > 0 and float(np.max(w_scores)) >= 0.40:
                        final_offset = (w_t2_0 + w_idx_sub / SR) - actual_t1_0
                        fine_method = "waveform_16khz"
                        fine_peak_score = max(fine_peak_score, float(np.max(w_scores)))

    sec_clamped = max(0.0, min(0.96, second_best))
    headroom_ratio = (
        max(0.0, best_coarse_score - sec_clamped) / max(0.04, 1.0 - sec_clamped)
        if best_coarse_score > sec_clamped
        else 0.0
    )
    peak_quality = max(0.0, best_coarse_score) ** 2
    confidence = min(0.99, max(0.0, peak_quality * (0.30 + 0.70 * headroom_ratio)))

    # Shared full overlap bounds across raw file durations
    full_ov_s1 = max(0.0, -final_offset)
    full_ov_e1 = min(dur1, dur2 - final_offset)
    full_ov_s2 = max(0.0, full_ov_s1 + final_offset)
    full_ov_e2 = min(dur2, full_ov_e1 + final_offset)

    # Preview waveform bins strictly over decodable shared span
    prev_ov_s1 = max(0.0, -final_offset)
    prev_ov_e1 = min(len(s1) / SR, (len(s2) / SR) - final_offset)
    bins = 120
    if prev_ov_e1 - prev_ov_s1 > 0.1:
        p1_bins = _downsample_peaks(s1, prev_ov_s1, prev_ov_e1, bins=bins)
        p2_bins = _downsample_peaks(s2, prev_ov_s1 + final_offset, prev_ov_e1 + final_offset, bins=bins)
    else:
        p1_bins = [0.0] * bins
        p2_bins = [0.0] * bins

    return {
        "success": True,
        "offset_sec": round(float(final_offset), 4),
        "confidence": round(float(confidence), 3),
        "coarse_score": round(float(best_coarse_score), 3),
        "peak_score": round(float(fine_peak_score), 3),
        "method": fine_method,
        "angle1_duration": round(dur1, 4),
        "angle2_duration": round(dur2, 4),
        "overlap_duration": round(max(0.0, full_ov_e1 - full_ov_s1), 4),
        "suggested_trims": {
            "angle1_trim_start": round(full_ov_s1, 3),
            "angle1_trim_end": round(max(full_ov_s1, full_ov_e1), 3),
            "angle2_trim_start": round(full_ov_s2, 3),
            "angle2_trim_end": round(max(full_ov_s2, full_ov_e2), 3),
        },
        "waveform_preview": {
            "bins": bins,
            "overlap_start_cam1": round(prev_ov_s1, 3),
            "overlap_end_cam1": round(max(prev_ov_s1, prev_ov_e1), 3),
            "angle1_peaks": p1_bins,
            "angle2_peaks": p2_bins,
        },
    }
