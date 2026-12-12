"""Per-word boundary refinement on the 10 ms energy envelope (CPU, no model).

Whisper word edges (cross-attention) are off by 0.1-0.8 s around pauses: a word after a pause
starts where the previous one ended, word-final fricatives (s, sh, st, z) are cut off, and ends
stretch into pauses. Measured 2026-11-12 on 23 pause-adjacent edges (DIWALI clip, 9-59 s):
median |error| 160 ms before this pass (whisper.cpp -ml 1: 940 ms).

Runs after audio_events.reanchor_words in AudioTranscriber._anchor_to_audio and on demand
("Refine word timing", POST /api/refine_word_timing). Never drops or reorders words (INV-011),
never touches text / is_deleted, and words with timing_locked (hand-nudged) never move.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from scriptcut.engine.audio_events import FRAME_SEC, speech_threshold

SNAP = 0.08            # start / join snap window
TAIL = 0.30            # a word end may grow this far into a following gap while sound continues
HEAD = 0.20            # a word start after a gap may reach back this far over an onset fricative (f, s, sh)
SPLIT_PAUSE = 0.15     # a silence this long inside a word is not part of the word
TAIL_MAX = 0.25        # speech before such a silence shorter than this is the previous word's tail
MIN_SEG = 0.04         # active blips shorter than this inside a pause are noise
MIN_WORD = 0.04
ACTIVE_MARGIN = 6.0    # active = above the noise floor + this (below speech_threshold: fricatives)
VALLEY_DB = 6.0        # a join between touching words moves to a dip at least this deep
CONTIGUOUS = 0.02      # words closer than this touch

Region = Tuple[float, float]


def activity_threshold(db: np.ndarray) -> float:
    floor = float(np.percentile(db, 20))
    return min(speech_threshold(db), floor + ACTIVE_MARGIN)


class Activity:
    """Active / inactive 10 ms frames. Frame i covers [i*0.01, i*0.01 + 0.02), centre i*0.01 + 0.01."""

    def __init__(self, db: np.ndarray):
        self.db = np.asarray(db, dtype=np.float32)
        self.active = self.db >= activity_threshold(self.db)
        self.n = len(self.db)

    def idx(self, t: float) -> int:
        return int(min(self.n - 1, max(0, round((t - 0.01) / FRAME_SEC))))

    @staticmethod
    def start_of(i: int) -> float:
        """Edge time where active frame i begins (frame i-1 inactive)."""
        return round(i * FRAME_SEC + 0.005, 3)

    @staticmethod
    def end_of(i: int) -> float:
        """Edge time where active frame i ends (frame i+1 inactive)."""
        return round(i * FRAME_SEC + 0.015, 3)

    def is_active(self, t: float) -> bool:
        return bool(self.active[self.idx(t)])

    def runs(self, a: float, b: float, active: bool) -> List[Region]:
        """Runs of frames with the given activity whose centres lie in [a, b], as edge times."""
        i0, i1 = self.idx(a), self.idx(b)
        out, i = [], i0
        while i <= i1:
            if bool(self.active[i]) == active:
                j = i
                while j + 1 <= i1 and bool(self.active[j + 1]) == active:
                    j += 1
                out.append((self.start_of(i), self.end_of(j)))
                i = j + 1
            else:
                i += 1
        return out

    def segments(self, a: float, b: float) -> List[Region]:
        """Speech in [a, b]: active runs with gaps < SPLIT_PAUSE bridged and blips dropped."""
        merged: List[List[float]] = []
        for s, e in self.runs(a, b, True):
            s, e = max(a, s), min(b, e)
            if e - s < MIN_SEG:
                continue  # a noise blip inside a pause must not bridge it
            if merged and s - merged[-1][1] < SPLIT_PAUSE:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        return [(round(s, 3), round(e, 3)) for s, e in merged if e - s >= MIN_SEG]

    def walk(self, t: float, step: int, limit: float, until_active: bool) -> Optional[float]:
        """Walk frames from t (step +1 forward, -1 back) up to `limit` s until a frame's activity
        equals until_active; returns the edge time between the last frame left and that frame."""
        i = self.idx(t)
        for k in range(1, int(round(limit / FRAME_SEC)) + 1):
            j = i + step * k
            if j < 0 or j >= self.n:
                return None
            if bool(self.active[j]) == until_active:
                return self.start_of(j) if step > 0 else self.end_of(j)
        return None

    def quietest(self, a: float, b: float) -> Optional[float]:
        """Centre of the quietest frame in [a, b] (latest one on ties)."""
        if b <= a:
            return None
        i0, i1 = self.idx(a), self.idx(b)
        seg = self.db[i0:i1 + 1]
        if not len(seg):
            return None
        k = len(seg) - 1 - int(np.argmin(seg[::-1]))
        return round((i0 + k) * FRAME_SEC + 0.01, 3)

    def valley(self, t: float, lo: float, hi: float) -> Optional[float]:
        """Centre of the quietest frame within +-SNAP of t (inside [lo, hi]) if it is a real dip."""
        a, b = max(lo, t - SNAP), min(hi, t + SNAP)
        if b <= a:
            return None
        i0, i1 = self.idx(a), self.idx(b)
        seg = self.db[i0:i1 + 1]
        if not len(seg):
            return None
        k = int(np.argmin(seg))
        if float(self.db[self.idx(t)]) - float(seg[k]) < VALLEY_DB:
            return None
        return round((i0 + k) * FRAME_SEC + 0.01, 3)


def _expected_len(word: str) -> float:
    letters = sum(ch.isalpha() for ch in str(word))
    return 0.08 + 0.06 * max(1, letters)


def refine_word_boundaries(words: List[Dict[str, Any]], db: Optional[np.ndarray],
                           skip_ids: Optional[Sequence[Any]] = None) -> List[Any]:
    """Snap every word's start/end to the audio envelope (absolute times, frame 0 = t 0).
    Mutates words; returns the ids whose times changed. Words in skip_ids or with
    timing_locked=True keep their times and neighbours never move into them."""
    if db is None or len(db) < 3 or not words:
        return []
    act = Activity(db)
    skip = set(skip_ids or ())
    ws = sorted(words, key=lambda w: (w["start"], w["end"]))
    before = [(w["start"], w["end"]) for w in ws]
    locked = [bool(w.get("timing_locked")) or w.get("id") in skip for w in ws]
    n = len(ws)

    def touching(i: int) -> bool:  # word i ends where word i+1 starts
        return i + 1 < n and ws[i + 1]["start"] - ws[i]["end"] <= CONTIGUOUS

    # 1. A long silence inside a word: the word lives on one side of it.
    for i, w in enumerate(ws):
        if locked[i] or w["end"] - w["start"] < SPLIT_PAUSE + 2 * MIN_SEG:
            continue
        segs = act.segments(w["start"], w["end"])
        if len(segs) < 2:
            continue
        prev_touch = i > 0 and not locked[i - 1] and touching(i - 1)
        if prev_touch and segs[0][1] - segs[0][0] < TAIL_MAX:
            ws[i - 1]["end"] = segs[0][1]          # first bit = the previous word's tail
            segs = segs[1:]
        if len(segs) >= 2 and segs[0][1] - segs[0][0] >= TAIL_MAX:
            exp = _expected_len(w["word"])
            pick = min(range(len(segs)), key=lambda k: abs((segs[k][1] - segs[k][0]) - exp))
        else:
            pick = len(segs) - 1
        new_s, new_e = segs[pick]
        if pick > 0:
            if prev_touch:
                ws[i - 1]["end"] = segs[pick - 1][1]   # speech before the word = the previous word's tail
            else:
                new_s = segs[0][0]
        if pick + 1 < len(segs):
            if touching(i) and not locked[i + 1]:
                ws[i + 1]["start"] = segs[pick + 1][0]   # uncovered speech = the next word's head
            else:
                new_e = segs[-1][1]
        w["start"], w["end"] = new_s, max(new_e, new_s + MIN_WORD)

    # 2. Joins between touching words: a silence near the join splits them, else the deepest dip.
    for i in range(n - 1):
        a, b = ws[i], ws[i + 1]
        if locked[i] or locked[i + 1] or not touching(i):
            continue
        t = b["start"]
        lo, hi = a["start"] + MIN_WORD, b["end"] - MIN_WORD
        if hi <= lo:
            continue
        gaps = [(s, e) for s, e in act.runs(max(lo, t - SNAP), min(hi, t + SNAP), False) if s >= lo and e <= hi]
        if gaps:
            s, e = min(gaps, key=lambda g: 0.0 if g[0] <= t <= g[1] else min(abs(g[0] - t), abs(g[1] - t)))
            more = act.walk(e - 0.005, 1, max(0.0, hi - e), True) if e < hi else None
            a["end"], b["start"] = s, (more if more is not None and more <= hi else e)
            continue
        v = act.valley(t, lo, hi)
        if v is not None:
            a["end"] = b["start"] = v

    # 3. Edges next to a gap (and the first / last word): onset and offset on the energy.
    for i, w in enumerate(ws):
        if locked[i]:
            continue
        if i == 0 or not touching(i - 1):
            lo = ws[i - 1]["end"] if i > 0 else 0.0
            if act.is_active(w["start"]):
                on = act.walk(w["start"], -1, HEAD, False)       # sound began earlier (onset fricative)
                if on is not None and on >= lo:
                    w["start"] = on
            else:
                on = act.walk(w["start"], 1, SNAP, True)         # start sits in silence
                if on is not None and on <= w["end"] - MIN_WORD:
                    w["start"] = on
        if not touching(i):
            hi = ws[i + 1]["start"] if i + 1 < n else w["end"] + TAIL
            if act.is_active(w["end"]):
                off = act.walk(w["end"], 1, TAIL, False)         # trailing consonant still sounding
                if off is None:                                   # long tail: end at its quietest point
                    off = act.quietest(w["end"], min(hi, w["end"] + TAIL))
                if off is not None:
                    w["end"] = min(off, hi)
            else:
                off = act.walk(w["end"], -1, SNAP, True)         # end sits in silence
                if off is not None and off >= w["start"] + MIN_WORD:
                    w["end"] = off
        w["start"] = round(w["start"], 3)
        w["end"] = round(max(w["end"], w["start"] + MIN_WORD), 3)

    # Never overlap a neighbour; a locked word wins.
    for i in range(1, n):
        if ws[i]["start"] < ws[i - 1]["end"]:
            if locked[i] and not locked[i - 1]:
                ws[i - 1]["end"] = ws[i]["start"]
            elif not locked[i]:
                ws[i]["start"] = ws[i - 1]["end"]
                if ws[i]["end"] < ws[i]["start"] + MIN_WORD:
                    ws[i]["end"] = round(ws[i]["start"] + MIN_WORD, 3)
    return [w.get("id") for w, (s, e) in zip(ws, before) if (w["start"], w["end"]) != (s, e)]
