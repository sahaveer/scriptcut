"""How each clip's picture fills the project frame. The preview and the export both use these numbers.

Sizes are upright display sizes. A position is 0 (left or top edge) to 1 (right or bottom edge).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

# Sizes a crop is scaled down to, largest first. A picture is never enlarged for them.
_LADDERS = (
    [(2160, 3840), (1440, 2560), (1080, 1920), (720, 1280)],
    [(3840, 2160), (2560, 1440), (1920, 1080), (1280, 720)],
)


def _same_shape(w: float, h: float, cw: float, ch: float) -> bool:
    return abs(w / h - cw / ch) < 0.01


def crop_rect(w: int, h: int, canvas_w: int, canvas_h: int, position: float = 0.5) -> Optional[Tuple[int, int, int, int]]:
    """Largest (x, y, w, h) of the frame's shape inside the picture; None when the shapes already match."""
    if min(w, h, canvas_w, canvas_h) <= 0 or _same_shape(w, h, canvas_w, canvas_h):
        return None
    ratio = canvas_w / canvas_h
    cw, ch = (h * ratio, h) if w / h > ratio else (w, w / ratio)
    cw, ch = int(cw) // 2 * 2, int(ch) // 2 * 2
    position = max(0.0, min(1.0, position))
    x, y = int((w - cw) * position) // 2 * 2, int((h - ch) * position) // 2 * 2
    return x, y, cw, ch


def output_size(w: int, h: int, canvas_w: int, canvas_h: int) -> Tuple[int, int]:
    """Size of the finished video when its first clip is w x h."""
    rect = crop_rect(w, h, canvas_w, canvas_h)
    if rect is None:
        return w, h
    for ladder in _LADDERS:
        for lw, lh in ladder:
            if lw <= rect[2] and lh <= rect[3] and _same_shape(lw, lh, canvas_w, canvas_h):
                return lw, lh
    return rect[2], rect[3]


def export_filters(clips: List[Dict[str, Any]], canvas: Tuple[int, int], position: float = 0.5) -> List[Optional[str]]:
    """One ffmpeg filter per clip (None keeps the picture as recorded). All clips end at the same size."""
    out = output_size(clips[0]["width"], clips[0]["height"], *canvas)
    filters: List[Optional[str]] = []
    for clip in clips:
        w, h = clip["width"], clip["height"]
        rect = crop_rect(w, h, *canvas, position)
        steps = []
        if rect:
            x, y, w, h = rect
            steps.append(f"crop={w}:{h}:{x}:{y}")
        if (w, h) != out:
            steps.append(f"scale={out[0]}:{out[1]}:flags=lanczos")
        filters.append(",".join(steps + ["setsar=1"]) if steps else None)
    return filters


def preview_crop(clip: Dict[str, Any], preview: Tuple[int, int], canvas: Tuple[int, int],
                 position: float = 0.5) -> List[float]:
    """The part of the preview file to show for a clip, as fractions [x, y, w, h].

    preview: size of the preview file. A clip of another shape sits between black bars in it."""
    w, h = clip["width"], clip["height"]
    pw, ph = preview
    if min(w, h, pw, ph) <= 0:
        return [0.0, 0.0, 1.0, 1.0]
    k = min(pw / w, ph / h)
    x, y, cw, ch = crop_rect(w, h, *canvas, position) or (0, 0, w, h)
    left, top = (pw - w * k) / 2 + x * k, (ph - h * k) / 2 + y * k
    return [round(v, 5) for v in (left / pw, top / ph, cw * k / pw, ch * k / ph)]
