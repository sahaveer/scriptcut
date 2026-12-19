from typing import List, Dict, Any, Optional, Set
import re

CAPTION_PRESETS = {
    "one_word_punch": {
        "name": "One Word Punch",
        "description": "One word at a time with a punch entry. Every word is its own caption; stitch words into an emphasis phrase afterwards",
        "max_words": 1,
        "uppercase": True,
        "stream_case": "natural",
        "primary_color": "#FFD700",
        "secondary_color": "#FFFFFF",
        "outline_color": "#000000",
        "font_family": "Montserrat Black",
        "font_size": 64,
        "box_enabled": False
    },
    "bold_pop": {
        "name": "Bold Pop",
        "description": "Uppercase bold yellow & white text with heavy dark outline, 3-4 words per line",
        "max_words": 4,
        "uppercase": True,
        "primary_color": "#FFD700",
        "secondary_color": "#FFFFFF",
        "outline_color": "#000000",
        "font_family": "Montserrat Black",
        "font_size": 48,
        "box_enabled": False
    },
    "hybrid_serif_accent": {
        "name": "Sans + Serif Accent",
        "description": "Bold modern sans with Playfair italic serif accents on emotional punch words",
        "max_words": 3,
        "uppercase": False,
        "primary_color": "#FFFFFF",
        "secondary_color": "#FF3B30",
        "outline_color": "#000000",
        "font_family": "Inter",
        "accent_font_family": "Playfair Display",
        "font_size": 46,
        "box_enabled": False,
        "has_accent": True
    },
    "premium_documentary": {
        "name": "Dark Pill",
        "description": "Clean, understated subtitles wrapped in a high-contrast dark rounded pill backdrop for maximum legibility",
        "max_words": 3,
        "uppercase": False,
        "primary_color": "#FFFFFF",
        "secondary_color": "#F1F5F9",
        "outline_color": "#000000",
        "font_family": "Inter",
        "font_size": 40,
        "box_enabled": True,
        "box_color": "#D0000000",
        "box_radius": 8.0,
        "box_padding": 10.0
    },
    "wall_text_poetic": {
        "name": "Poetic Surface",
        "description": "Literary Playfair Display bold serif in phrase chunks, styled as physical surface text",
        "max_words": 6,
        "uppercase": False,
        "primary_color": "#0F172A",
        "secondary_color": "#334155",
        "outline_color": "#FFFFFF",
        "font_family": "Playfair Display",
        "font_size": 44,
        "box_enabled": False
    },
    "neon": {
        "name": "Neon",
        "description": "Vibrant glowing cyan text for modern tech & gaming reels",
        "max_words": 5,
        "uppercase": False,
        "primary_color": "#00F0FF",
        "secondary_color": "#FF007F",
        "outline_color": "#050515",
        "font_family": "Inter",
        "font_size": 44,
        "box_enabled": False
    },
    "clean": {
        "name": "Clean",
        "description": "Minimalist white subtitles with gentle shadow for podcasts and talking head videos",
        "max_words": 7,
        "uppercase": False,
        "primary_color": "#FFFFFF",
        "secondary_color": "#E2E8F0",
        "outline_color": "#0F172A",
        "font_family": "Inter",
        "font_size": 38,
        "box_enabled": False
    },
    "bilingual": {
        "name": "Bilingual",
        "description": "High contrast gold-accented typography designed for Indian bilingual speech",
        "max_words": 5,
        "uppercase": False,
        "primary_color": "#FBBF24",
        "secondary_color": "#FFFFFF",
        "outline_color": "#000000",
        "font_family": "Inter",
        "font_size": 42,
        "box_enabled": False
    }
}

# Keys used by older project files (kept so they still load).
CAPTION_PRESETS["neon_cyber"] = CAPTION_PRESETS["neon"]
CAPTION_PRESETS["cinematic_clean"] = CAPTION_PRESETS["clean"]
CAPTION_PRESETS["bilingual_india"] = CAPTION_PRESETS["bilingual"]

FREE_CAPTION_PRESETS = ("bold_pop", "clean", "neon", "bilingual")

EMPHASIS_KEYWORDS = {
    "again", "never", "always", "every", "secret", "growth", "free", "impossible",
    "money", "mistake", "stop", "rich", "power", "rule", "truth", "viral",
    "clone", "ship", "crazy", "craziest", "hack", "killer", "dead"
}

def is_emphasis_candidate(word_text: str, duration: float) -> bool:
    """Detect whether a word qualifies for an emotional accent style."""
    clean = re.sub(r"[^\w]", "", word_text).lower()
    if clean in EMPHASIS_KEYWORDS:
        return True
    if word_text.endswith("!"):
        return True
    if word_text.isupper() and len(word_text) >= 3:
        return True
    if duration >= 0.45:  # Vocal drawl or held emphasis
        return True
    return False

def pack_words_into_cues(
    words: List[Dict[str, Any]],
    style_key: str = "bold_pop",
    break_before_word_ids: Optional[Set[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Pack word tokens into rhythmic subtitle cues according to preset style rules.
    Omit words marked as deleted. Tags emphasis words for hybrid presets.
    Never packs words across a reordered timeline seam or non-monotonic jump.
    """
    preset = CAPTION_PRESETS.get(style_key, CAPTION_PRESETS["bold_pop"])
    max_words = preset.get("max_words", 5)
    uppercase = preset.get("uppercase", False)
    has_accent = preset.get("has_accent", False)
    break_ids = set(break_before_word_ids or ())

    kept_words = [w for w in words if not w.get("is_deleted")]
    if not kept_words:
        return []

    cues = []
    chunk = []

    for i, w in enumerate(kept_words):
        chunk.append(w)
        # End cue if chunk reached max_words, gap > 0.4s, sentence punct, or next word crosses a timeline seam
        is_last = (i == len(kept_words) - 1)
        ends_sentence = w["word"].rstrip().endswith((".", "!", "?"))
        has_pause_next = False
        is_seam_next = False
        if not is_last:
            nxt = kept_words[i + 1]
            if nxt.get("id") in break_ids or nxt["start"] < w["end"] - 1e-6:
                is_seam_next = True
            else:
                gap = nxt["start"] - w["end"]
                if gap > 0.4:
                    has_pause_next = True

        if len(chunk) >= max_words or ends_sentence or has_pause_next or is_seam_next or is_last:
            c_text = " ".join(item["word"] for item in chunk)
            if uppercase and preset.get("stream_case") != "natural":
                c_text = c_text.upper()

            # Check if any word in chunk is an accent word
            accent_word = None
            if has_accent:
                for item in chunk:
                    dur = item.get("end", 0.0) - item.get("start", 0.0)
                    if is_emphasis_candidate(item.get("word", ""), dur):
                        accent_word = item.get("word")
                        break

            cues.append({
                "id": len(cues) + 1,
                "start": chunk[0]["start"],
                "end": chunk[-1]["end"],
                "text": c_text,
                "word_count": len(chunk),
                "words": [{"id": item.get("id"), "word": item.get("word"), "start": item.get("start"), "end": item.get("end")} for item in chunk],
                "accent_word": accent_word
            })
            chunk = []

    return cues


def is_monotonic_keeps(keep_segments: List[Dict[str, float]]) -> bool:
    """Return True when keep segments are ordered monotonically in source time."""
    for a, b in zip(keep_segments, keep_segments[1:]):
        if float(a["end"]) > float(b["start"]) + 1e-6:
            return False
    return True


def map_source_to_timeline(source_t: float, keep_segments: List[Dict[str, float]]) -> float:
    """
    Map a source timestamp (seconds) onto the edited output timeline (seconds).
    Preserves cumulative fast-path for chronological keeps, and maps non-monotonic
    (cut-and-moved) timelines onto the matching keep segment offset.
    """
    if not keep_segments:
        return 0.0
    if is_monotonic_keeps(keep_segments):
        return sum(max(0.0, min(source_t, float(k["end"])) - float(k["start"])) for k in keep_segments)

    accum = 0.0
    best_dist = float("inf")
    best_tl = 0.0
    for k in keep_segments:
        ks = float(k["start"])
        ke = float(k["end"])
        dur = max(0.0, ke - ks)
        if ks - 1e-6 <= source_t <= ke + 1e-6:
            return accum + max(0.0, min(source_t, ke) - ks)
        if source_t < ks:
            dist = ks - source_t
            edge_tl = accum
        else:
            dist = source_t - ke
            edge_tl = accum + dur
        if dist < best_dist:
            best_dist = dist
            best_tl = edge_tl
        accum += dur
    return best_tl


def shift_cue_word(cues: List[Dict[str, Any]], cue_index: int, direction: int) -> List[Dict[str, Any]]:
    """
    Move a word between adjacent subtitle cues without losing Whisper acoustic timing.
    direction < 0: Move first word of cue_index up into cue_index - 1.
    direction > 0: Move last word of cue_index down into cue_index + 1.
    """
    if cue_index < 0 or cue_index >= len(cues):
        return cues
    target_idx = cue_index + direction
    if target_idx < 0 or target_idx >= len(cues):
        return cues

    current = cues[cue_index]
    target = cues[target_idx]

    if not current.get("words"):
        tokens = current.get("text", "").strip().split()
        dur = max(0.01, (current["end"] - current["start"]) / max(1, len(tokens)))
        current["words"] = [{"id": f"w_{i}", "word": t, "start": current["start"] + i * dur, "end": current["start"] + (i + 1) * dur} for i, t in enumerate(tokens)]
    if not target.get("words"):
        tokens = target.get("text", "").strip().split()
        dur = max(0.01, (target["end"] - target["start"]) / max(1, len(tokens)))
        target["words"] = [{"id": f"w_{i}", "word": t, "start": target["start"] + i * dur, "end": target["start"] + (i + 1) * dur} for i, t in enumerate(tokens)]

    if direction < 0:
        if len(current["words"]) <= 1:
            moved = current["words"].pop(0)
            target["words"].append(moved)
            target["end"] = moved["end"]
            target["text"] = (target["text"].strip() + " " + moved["word"]).strip()
            target["word_count"] = len(target["words"])
            cues.pop(cue_index)
        else:
            moved = current["words"].pop(0)
            target["words"].append(moved)
            target["end"] = moved["end"]
            target["text"] = (target["text"].strip() + " " + moved["word"]).strip()
            target["word_count"] = len(target["words"])

            current["start"] = current["words"][0]["start"]
            lines = current.get("text", "").splitlines()
            if lines and lines[0].strip().startswith(moved["word"]):
                lines[0] = lines[0].strip()[len(moved["word"]):].strip()
                if not lines[0]:
                    lines.pop(0)
                current["text"] = "\n".join(lines)
            else:
                current["text"] = " ".join(w["word"] for w in current["words"])
            current["word_count"] = len(current["words"])
    else:
        if len(current["words"]) <= 1:
            moved = current["words"].pop()
            target["words"].insert(0, moved)
            target["start"] = moved["start"]
            target["text"] = (moved["word"] + " " + target["text"].strip()).strip()
            target["word_count"] = len(target["words"])
            cues.pop(cue_index)
        else:
            moved = current["words"].pop()
            target["words"].insert(0, moved)
            target["start"] = moved["start"]
            target["text"] = (moved["word"] + " " + target["text"].strip()).strip()
            target["word_count"] = len(target["words"])

            current["end"] = current["words"][-1]["end"]
            lines = current.get("text", "").splitlines()
            if lines and lines[-1].strip().endswith(moved["word"]):
                lines[-1] = lines[-1].strip()[:-len(moved["word"])].strip()
                if not lines[-1]:
                    lines.pop()
                current["text"] = "\n".join(lines)
            else:
                current["text"] = " ".join(w["word"] for w in current["words"])
            current["word_count"] = len(current["words"])

    for i, c in enumerate(cues):
        c["id"] = i + 1

    return cues


def format_ass_timestamp(seconds: float) -> str:
    """Format float seconds into ASS timestamp: H:MM:SS.cs"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def hex_to_ass_color(hex_color: str, default: str = "&H00FFFFFF&") -> str:
    """Convert #RRGGBB or #RGB to ASS format &H00BBGGRR&."""
    c = hex_color.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) == 6:
        r, g, b = c[0:2], c[2:4], c[4:6]
        return f"&H00{b.upper()}{g.upper()}{r.upper()}&"
    return default


def generate_canonical_ass(
    cues: List[Dict[str, Any]],
    keep_segments: List[Dict[str, float]],
    output_ass_path: str,
    video_width: int,
    video_height: int,
    style_key: str = "bold_pop",
    position_y: float = 0.82,
    custom_styles: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Generate standard ASS subtitle script matching browser preview 1:1 (INV-001).
    - Resolution-independent scale: min(W, H) / 720.0
    - Center anchor: \\an5\\pos(video_width * 0.5, video_height * position_y)
    - PlayResX == video_width, PlayResY == video_height
    - Respects line breaks (converted to \\N)
    """
    from pathlib import Path
    custom = custom_styles or {}
    preset = CAPTION_PRESETS.get(style_key, CAPTION_PRESETS["bold_pop"])

    scale = min(video_width, video_height) / 720.0
    base_font_size = float(custom.get("fontSize") or preset.get("font_size", 44))
    font_size = max(12, int(round(base_font_size * scale)))

    font_family = custom.get("fontFamily") or preset.get("font_family", "Montserrat")
    if font_family == "Impact":
        font_family = "Impact"

    primary_hex = custom.get("primaryColor") or preset.get("secondary_color", "#FFFFFF")
    active_hex = custom.get("activeColor") or preset.get("primary_color", "#FFD700")
    outline_hex = preset.get("outline_color", "#000000")

    ass_primary = hex_to_ass_color(primary_hex, "&H00FFFFFF&")
    ass_outline = hex_to_ass_color(outline_hex, "&H00000000&")
    ass_back = "&H80000000&" if (custom.get("boxStyle") == "boxed" or preset.get("box_enabled")) else "&H00000000&"

    bold_flag = -1 if custom.get("bold", True) else 0
    italic_flag = -1 if custom.get("italic", False) else 0
    border_style = 3 if (custom.get("boxStyle") == "boxed" or preset.get("box_enabled")) else 1
    outline_width = max(1.0, round(3.5 * scale, 1))
    shadow_depth = 1.5 * scale if border_style == 1 else 0.0

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {video_width}
PlayResY: {video_height}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_family},{font_size},{ass_primary},&H00000000&,{ass_outline},{ass_back},{bold_flag},{italic_flag},0,0,100,100,0,0,{border_style},{outline_width},{shadow_depth},5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    def map_to_timeline(source_t: float) -> float:
        return map_source_to_timeline(source_t, keep_segments)

    dialogues = []
    center_x = video_width * 0.5
    center_y = video_height * max(0.05, min(0.95, position_y))

    for cue in cues:
        raw_start = cue.get("start", 0.0)
        raw_end = cue.get("end", 0.0)
        tl_start = map_to_timeline(raw_start)
        tl_end = map_to_timeline(raw_end)

        if tl_end <= tl_start + 0.04:
            continue

        raw_text = cue.get("text", "").strip()
        if custom.get("uppercase", preset.get("uppercase", True)):
            raw_text = raw_text.upper()

        text_lines = [l.strip() for l in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        text_lines = [l for l in text_lines if l]
        ass_text = "\\N".join(text_lines)

        start_str = format_ass_timestamp(tl_start)
        end_str = format_ass_timestamp(tl_end)

        pos_tag = f"\\an5\\pos({center_x:.1f},{center_y:.1f})"
        dialogues.append(f"Dialogue: 0,{start_str},{end_str},Default,,0,0,0,,{{{pos_tag}}}{ass_text}")

    full_ass = header + "\n".join(dialogues) + "\n"
    Path(output_ass_path).write_text(full_ass, encoding="utf-8")
    return output_ass_path

def hex_to_argb(hex_str: str) -> str:
    """Convert #RRGGBB or #AARRGGBB format expected by Drift / Qt QColor."""
    c = hex_str.strip().lstrip("#")
    if len(c) == 6:
        return f"#ff{c.lower()}"
    elif len(c) == 8:
        return f"#{c.lower()}"
    return "#ffffffff"

def build_drift_text_style(preset_key: str = "bold_pop") -> Dict[str, Any]:
    """
    Generate native CutWire Drift v14 TextStyle JSON schema.
    Provides identical font, stroke outline, colors, pill backgrounds, and positioning in Drift GPU preview.
    """
    preset = CAPTION_PRESETS.get(preset_key, CAPTION_PRESETS["bold_pop"])
    primary_color = hex_to_argb(preset.get("primary_color", "#FFFFFF"))
    outline_color = hex_to_argb(preset.get("outline_color", "#000000"))
    font_size = preset.get("font_size", 48)
    font_family = preset.get("font_family", "Inter")
    box_enabled = preset.get("box_enabled", False)
    box_color = hex_to_argb(preset.get("box_color", "#D0000000"))
    box_radius = preset.get("box_radius", 4.0)
    box_padding = preset.get("box_padding", 8.0)
    
    layers = [
        {
            "id": "l_stroke_outline",
            "kind": "stroke",
            "enabled": True,
            "paint": {
                "kind": "solid",
                "color": outline_color
            },
            "opacity": 1.0,
            "blend": "Normal",
            "offsetX": 0.0,
            "offsetY": 0.0,
            "blur": 0.0,
            "width": 6.0 if not box_enabled else 2.0,
            "spread": 0.0,
            "scope": "All"
        },
        {
            "id": "l_solid_fill",
            "kind": "fill",
            "enabled": True,
            "paint": {
                "kind": "solid",
                "color": primary_color
            },
            "opacity": 1.0,
            "blend": "Normal",
            "offsetX": 0.0,
            "offsetY": 0.0,
            "blur": 0.0,
            "width": 0.0,
            "spread": 0.0,
            "scope": "All"
        }
    ]
    
    return {
        "packId": f"preset_{preset_key}",
        "fontFamily": font_family,
        "pixelSize": font_size,
        "fontWeight": 800 if preset.get("uppercase") else 700,
        "italic": (preset_key == "wall_text_poetic"),
        "layers": layers,
        "align": "Center",
        "valign": "Bottom",
        "wordWrap": True,
        "lineHeight": 1.15,
        "letterSpacing": 0.5,
        "boxEnabled": box_enabled,
        "boxColor": box_color,
        "boxPadding": box_padding,
        "boxRadius": box_radius,
        "underlineEnabled": False,
        "pathBend": 0.0
    }


# ---------------------------------------------------------------------------
# Emphasis phrases ("stitching", SRT STUDIO, 2026-11-12)
# The creator ticks adjacent single-word cues and stitches them into ONE emphasis cue:
# small setup words, the key word big, up to 2 tail words under it (EDITOR_RULES rule 14).
# Emphasis style IDs.
# Groups are stored by word id, so they survive a rebuild of the stream after PROOF READ edits.
# ---------------------------------------------------------------------------

EMPHASIS_STYLES = {
    "glow_serif_yellow": {"label": "Glow serif · yellow", "use_for": "positive / thesis words (default)"},
    "glow_serif_red": {"label": "Glow serif · red", "use_for": "negative, provocative or question beats"},
    "red_punch": {"label": "Red punch", "use_for": "short sharp negative words"},
    "zoom_hit": {"label": "Sudden zoom", "use_for": "numbers and shocking facts (video punches in 7%)"},
    "slide_left": {"label": "Slide from left", "use_for": "names, places, new topics"},
    "pop_strike": {"label": "Pop + strike-through", "use_for": "rejected / denied ideas"},
}
DEFAULT_EMPHASIS_STYLE = "glow_serif_yellow"
# How ONE key word of a phrase enters (creator 2026-11-13: "MERCHANT comes as typing while NAVY comes as pop").
# Missing = the phrase style's own entry. Same ids in the burner (dynamic_captions.py KEY_ENTRY).
# Hold (creator 2026-11-13): the phrase's big word(s) stay pinned while the following caption boxes play below it.
HOLD_OPTIONS = {"next": "through the next box", "next2": "through the next 2 boxes", "sentence": "to the end of the sentence"}
HOLD_MAX_BOXES = 4


def hold_box_count(cues: List[Dict[str, Any]], index: int, hold: Optional[str]) -> int:
    """How many caption boxes after cues[index] a held phrase stays on screen for (0 = no hold)."""
    if hold == "next":
        n = 1
    elif hold == "next2":
        n = 2
    elif hold == "sentence":
        n = 0
        for k in range(index, min(len(cues), index + 1 + HOLD_MAX_BOXES)):
            if k > index:
                n += 1
            if str(cues[k].get("text", "")).rstrip().endswith((".", "?", "!")):
                break
    else:
        return 0
    return max(0, min(n, HOLD_MAX_BOXES, len(cues) - 1 - index))


KEY_WORD_ENTRIES = {
    "type": "Typing (letters appear, keyboard sound)",
    "pop": "Pop (springs in big, pop sound)",
    "punch": "Punch (hard spring, punch sound)",
    "rise": "Rise (fades up, soft whoosh)",
    "zoom": "Zoom hit (crashes in, impact)",
    "slide": "Slide from left (whoosh)",
}
_NEGATORS = {"not", "no", "never", "nor", "neither", "don't", "dont", "can't", "cant", "won't", "isn't", "didn't"}
_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "so", "to", "of", "in", "on", "at", "for", "with", "is", "are", "was",
    "were", "be", "it", "this", "that", "i", "you", "we", "they", "he", "she", "me", "my", "your", "our", "do",
    "if", "as", "by", "from", "just", "like", "i'm", "it's", "what", "how", "why", "can", "will", "about",
}


def _clean(word: str) -> str:
    return re.sub(r"[^\w']", "", str(word or "")).lower()


def suggest_key_word_ids(words: List[Dict[str, Any]]) -> List[Any]:
    """Pick the key word of a phrase: a number first, else the longest non-filler word."""
    if not words:
        return []
    for w in words:
        if re.search(r"\d|%", str(w.get("word", ""))):
            return [w.get("id")]
    candidates = [w for w in words if _clean(w.get("word")) not in _STOPWORDS] or list(words)
    best = max(candidates, key=lambda w: len(_clean(w.get("word"))))
    return [best.get("id")]


def suggest_emphasis_style(words: List[Dict[str, Any]], key_word_ids: List[Any]) -> str:
    """Context rules from caption_presets.json, kept to the safe ones; the creator can always change it."""
    ids = [w.get("id") for w in words]
    key_idx = next((i for i, wid in enumerate(ids) if wid in set(key_word_ids or [])), None)
    if key_idx is not None:
        key_text = str(words[key_idx].get("word", ""))
        if re.search(r"\d|%", key_text):
            return "zoom_hit"
        if key_idx > 0 and _clean(words[key_idx - 1].get("word")) in _NEGATORS:
            return "pop_strike"
    if str(words[-1].get("word", "")).rstrip().endswith("?"):
        return "glow_serif_red"
    return DEFAULT_EMPHASIS_STYLE


def is_caps_token(token: str) -> bool:
    """A typed emphasis word: at least two letters, all upper case ("MERCHANT", "I'M"; not "I", not "50")."""
    letters = [ch for ch in str(token or "") if ch.isalpha()]
    return len(letters) >= 2 and all(ch.isupper() for ch in letters)


def map_tokens_to_words(text: str, words: List[Dict[str, Any]]):
    """[(start, end, token, word_index or None)] for every whitespace token of a cue's text.
    Positional when the counts match, otherwise aligned on the cleaned word text (typed extras map to None)."""
    import difflib
    toks = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\S+", text or "")]
    if len(toks) == len(words):
        return [(a, b, t, i) for i, (a, b, t) in enumerate(toks)]
    sm = difflib.SequenceMatcher(a=[_clean(t) for _, _, t in toks], b=[_clean(w.get("word")) for w in words], autojunk=False)
    m = {}
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            m[blk.a + k] = blk.b + k
    return [(a, b, t, m.get(i)) for i, (a, b, t) in enumerate(toks)]


def key_ids_from_text(cue: Dict[str, Any]) -> List[Any]:
    words = cue.get("words") or []
    return [words[wi].get("id") for _, _, t, wi in map_tokens_to_words(cue.get("text", ""), words)
            if wi is not None and is_caps_token(t)]


def recase_text(text: str, words: List[Dict[str, Any]], key_ids: List[Any]) -> str:
    """Key words in CAPS, every other word back to its natural case; spacing and line breaks are kept."""
    keys, out, last = set(key_ids or []), [], 0
    for a, b, t, wi in map_tokens_to_words(text, words):
        out.append(text[last:a])
        if wi is not None:
            if words[wi].get("id") in keys:
                t = t.upper()
            elif is_caps_token(t):
                orig = str(words[wi].get("word", ""))
                t = orig if (_clean(orig) == _clean(t) and not is_caps_token(orig)) else t.lower()
        out.append(t)
        last = b
    out.append(text[last:])
    return "".join(out)


def natural_text(words: List[Dict[str, Any]], key_ids: List[Any]) -> str:
    keys = set(key_ids or [])
    out = []
    for w in words:
        t = str(w.get("word", ""))
        out.append(t.upper() if w.get("id") in keys else (t.lower() if is_caps_token(t) else t))
    return " ".join(out)


def _cue_from_words(words: List[Dict[str, Any]], uppercase: bool) -> Dict[str, Any]:
    text = " ".join(str(w.get("word", "")) for w in words)
    return {
        "start": words[0].get("start"),
        "end": words[-1].get("end"),
        "text": text.upper() if uppercase else text,
        "word_count": len(words),
        "words": [{"id": w.get("id"), "word": w.get("word"), "start": w.get("start"), "end": w.get("end")} for w in words],
        "accent_word": None,
    }


def apply_emphasis_groups(
    cues: List[Dict[str, Any]],
    groups: Optional[List[Dict[str, Any]]],
    style_key: str = "bold_pop",
    word_entries: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """
    Merge each valid emphasis group into one emphasis cue, leaving every other cue as it is
    (manual SRT text / line breaks are kept for cues whose words did not change).
    A group is valid when all its word ids are present and contiguous, in order, in the stream.
    A cue still flagged as emphasis whose group is gone (unstitched) is re-split with the preset.
    word_entries ({str(word_id): entry}) adds a per-word entry animation to whichever cue holds the word;
    an entry stored on an emphasis group wins over it.
    """
    if not cues or any(not c.get("words") for c in cues):
        return list(cues or [])  # legacy cues without word data: leave untouched rather than drop text
    preset = CAPTION_PRESETS.get(style_key, CAPTION_PRESETS["bold_pop"])
    uppercase = preset.get("uppercase", False) and preset.get("stream_case") != "natural"
    flat = [(ci, w) for ci, c in enumerate(cues or []) for w in (c.get("words") or [])]
    by_ids = {tuple(w.get("id") for w in (c.get("words") or [])): c for c in cues or []}
    pos = {w.get("id"): i for i, (_, w) in enumerate(flat)}
    global_entries = {str(k): v for k, v in (word_entries or {}).items() if v in KEY_WORD_ENTRIES}

    starts: Dict[int, Dict[str, Any]] = {}
    for g in groups or []:
        ids = list(g.get("word_ids") or [])
        if len(ids) < 2 or any(wid not in pos for wid in ids):
            continue
        p0 = pos[ids[0]]
        if [pos[wid] for wid in ids] != list(range(p0, p0 + len(ids))):
            continue
        if any(p0 <= s < p0 + len(ids) or s <= p0 < s + len(sg["word_ids"]) for s, sg in starts.items()):
            continue  # overlapping groups: first one wins
        starts[p0] = g

    out: List[Dict[str, Any]] = []
    buf: List[Dict[str, Any]] = []
    buf_ci: Optional[int] = None

    def with_entries(cue: Dict[str, Any]) -> Dict[str, Any]:
        if not global_entries:
            return cue
        ids = [str(w.get("id")) for w in (cue.get("words") or [])]
        found = {wid: global_entries[wid] for wid in ids if wid in global_entries}
        if found:
            cue["key_entries"] = {**found, **(cue.get("key_entries") or {})}
        return cue

    def flush():
        nonlocal buf, buf_ci
        if not buf:
            return
        orig = cues[buf_ci]
        orig_ids = [w.get("id") for w in (orig.get("words") or [])]
        same = orig_ids == [w.get("id") for w in buf]
        if orig.get("emphasis"):
            # unstitched (or broken) phrase: back to the preset's packing
            out.extend(with_entries(c) for c in pack_words_into_cues(buf, style_key))
        elif same:
            out.append(with_entries(dict(orig)))
        else:
            out.append(with_entries(_cue_from_words(buf, uppercase)))
        buf, buf_ci = [], None

    i = 0
    while i < len(flat):
        if i in starts:
            flush()
            g = starts[i]
            n = len(g["word_ids"])
            words = [w for _, w in flat[i:i + n]]
            cue = _cue_from_words(words, uppercase)
            keys = [k for k in (g.get("key_word_ids") or []) if k in set(g["word_ids"])] or suggest_key_word_ids(words)
            style = g.get("style") if g.get("style") in EMPHASIS_STYLES else suggest_emphasis_style(words, keys)
            same = by_ids.get(tuple(w.get("id") for w in words))
            cue["text"] = recase_text(same.get("text", ""), words, keys) if same and same.get("text") else natural_text(words, keys)
            we = {wid: global_entries[wid] for wid in (str(x) for x in g["word_ids"]) if wid in global_entries}
            we.update({str(k): v for k, v in (g.get("word_entries") or {}).items()
                       if v in KEY_WORD_ENTRIES and str(k) in {str(x) for x in keys}})
            cue.update({"emphasis": True, "emphasis_style": style, "key_word_ids": keys, "key_entries": we,
                        "hold": g.get("hold") if g.get("hold") in HOLD_OPTIONS else None})
            out.append(cue)
            i += n
            continue
        ci, w = flat[i]
        if buf_ci is not None and ci != buf_ci:
            flush()
        buf_ci = ci
        buf.append(w)
        i += 1
    flush()
    for k, c in enumerate(out):
        c["id"] = k + 1
    return out
