import json
import logging

import uuid

import os

import re

import subprocess

import copy

import hashlib

logger = logging.getLogger(__name__)

from pathlib import Path

from datetime import datetime, timezone

from typing import List, Dict, Any, Optional, Set
from scriptcut.engine.caption_styler import build_drift_text_style, pack_words_into_cues, map_source_to_timeline, apply_emphasis_groups, suggest_key_word_ids, suggest_emphasis_style, EMPHASIS_STYLES, CAPTION_PRESETS, key_ids_from_text, map_tokens_to_words

from scriptcut.engine.runtime_paths import configure_local_engines

from scriptcut.engine.creator_profile import get_acoustic_settings

from scriptcut.engine.audio_mastering import FFMPEG_BIN

from scriptcut.engine.audio_events import load_envelope, quietest_point



# Ensure local ffmpeg/ffprobe binaries in AI/bin are in PATH

configure_local_engines()

FFPROBE_BIN = "ffprobe"



def probe_video(video_path: str) -> Dict[str, Any]:

    """Probe media duration and video geometry, using timeline defaults for audio."""

    cmd = [

        FFPROBE_BIN, "-v", "error",

        "-show_entries", "stream=codec_type,width,height,r_frame_rate,duration:stream_disposition=attached_pic:format=duration",

        "-of", "json",

        video_path

    ]

    try:

        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)

        data = json.loads(res.stdout)

        fmt = data.get("format", {})
        streams = data.get("streams", [])
        stream = next(
            (item for item in streams if item.get("codec_type") == "video"
             and not item.get("disposition", {}).get("attached_pic")),
            None,
        )
        if stream is None:
            audio = next((item for item in streams if item.get("codec_type") == "audio"), {})
            duration = float(audio.get("duration") or fmt.get("duration") or 0.0)
            if not audio or duration <= 0:
                raise ValueError("No usable audio or video stream")
            return {"width": 1920, "height": 1080, "fps": 30.0, "duration": duration}



        width = int(stream.get("width", 1920))

        height = int(stream.get("height", 1080))



        # Parse framerate (e.g., "30/1" or "29.97")

        r_fps = stream.get("r_frame_rate", "30/1")

        if "/" in r_fps:

            num, den = r_fps.split("/")

            fps = float(num) / max(float(den), 1.0)

        else:

            fps = float(r_fps)



        dur = float(stream.get("duration") or fmt.get("duration") or 0.0)

        if dur <= 0 or width <= 0 or height <= 0 or fps <= 0:

            raise ValueError("No usable video stream or duration")

        return {"width": width, "height": height, "fps": fps, "duration": dur}

    except Exception as e:

        raise ValueError(f"Cannot read video metadata: {e}") from e





def get_merged_acoustic_silences(raw_silences: List[Dict[str, Any]], bridge_gap: float = 0.08) -> List[Dict[str, Any]]:

    """Merges adjacent acoustic silences with tiny gaps (<= bridge_gap) into continuous pauses."""

    merged = []

    for s in sorted(raw_silences, key=lambda x: (x["start"], x["end"])):

        if not merged:

            merged.append(dict(s))

        else:

            last = merged[-1]

            if s["start"] <= last["end"] + bridge_gap:

                last["end"] = max(last["end"], s["end"])

                last["duration"] = round(last["end"] - last["start"], 2)

                last["kind"] = "breath" if last["duration"] < 0.35 else "silence"

            else:

                merged.append(dict(s))

    return merged





def harmonize_words_with_acoustic_silences(words: List[Dict[str, Any]], acoustic_silences: List[Dict[str, Any]]) -> List[Dict[str, Any]]:

    """

    Harmonizes Whisper word boundaries with true acoustic silence intervals.

    Frees dead air that Whisper absorbed into word boundaries:

    - Snaps word end backward when word speech finished before silence began.

    - Snaps word start forward when word speech started after silence ended.

    - Resolves words spanning across large acoustic pauses.

    Preserve hand-set times even when two locked words already overlap.

    """

    if not words or not acoustic_silences:

        return words



    sorted_words = sorted(words, key=lambda w: (w["start"], w["end"]))

    merged_silences = get_merged_acoustic_silences(acoustic_silences)



    for sil in merged_silences:

        s_st = float(sil["start"])

        s_en = float(sil["end"])

        s_dur = float(sil.get("duration", s_en - s_st))

        if s_dur < 0.20:

            continue



        for idx, w in enumerate(sorted_words):

            if w.get("timing_locked"):
                continue
            w_st = float(w["start"])

            w_en = float(w["end"])

            w_dur = w_en - w_st



            # Check overlap between word and silence

            ov_st = max(w_st, s_st)

            ov_en = min(w_en, s_en)

            ov_len = ov_en - ov_st



            if ov_len < 0.10:

                continue



            prev_w = sorted_words[idx - 1] if idx > 0 else None

            next_w = sorted_words[idx + 1] if idx < len(sorted_words) - 1 else None

            prev_gap = (w_st - prev_w["end"]) if prev_w else 999.0

            next_gap = (next_w["start"] - w_en) if next_w else 999.0



            # Determine whether word speech is before or after the silence

            # 1. Trailing pause absorbed: silence starts near word start, word ends near/inside silence

            if w_st < s_st + 0.08 and s_en >= w_en - 0.25:

                new_en = round(max(w_st + 0.06, s_st + 0.02), 3)

                if new_en < w_en:

                    w["end"] = new_en



            # 2. Leading pause absorbed: silence ends near word end, word starts near silence start

            elif s_en > w_st + 0.08 and s_st <= w_st + 0.25:

                new_st = round(min(w_en - 0.06, s_en - 0.02), 3)

                if new_st > w_st:

                    w["start"] = new_st



            # 3. Other bloated words spanning silence: compare spans

            elif s_dur >= 0.25:

                left_span = max(0.0, s_st - w_st)

                right_span = max(0.0, w_en - s_en)

                if left_span >= right_span:

                    new_en = round(max(w_st + 0.06, s_st + 0.02), 3)

                    if new_en < w_en:

                        w["end"] = new_en

                else:

                    new_st = round(min(w_en - 0.06, s_en - 0.02), 3)

                    if new_st > w_st:

                        w["start"] = new_st



    # Never manufacture space by moving a hand edit. If a conflict cannot
    # be resolved without losing a word, leave the existing overlap intact.
    for i, (left, right) in enumerate(zip(sorted_words, sorted_words[1:])):
        if left["end"] <= right["start"]:
            continue
        if left.get("timing_locked"):
            if not right.get("timing_locked") and right["end"] - left["end"] >= 0.04 - 1e-9:
                right["start"] = left["end"]
            continue

        end = round(right["start"], 3)
        start = min(left["start"], round(end - 0.04, 3))
        if i and sorted_words[i - 1].get("timing_locked") and start < sorted_words[i - 1]["end"]:
            continue
        left["start"], left["end"] = start, end

    return sorted_words





MIN_MANUAL_CUT_MS = 15


class DriftProjectModel:

    """

    Single Source of Truth (SSOT) Project Model based on Drift's native v14 schema.

    All edits in Script, Captions, and Overlays directly update this unified structure.

    """

    def __init__(self, video_path: str, project_name: str = "AI Video Edit", aspect_ratio: str = "16:9", metadata=None):

        self.video_path = os.path.abspath(video_path)

        self.project_name = project_name

        self.project_id = str(uuid.uuid4())

        self.created_at = datetime.now(timezone.utc).isoformat()



        meta = metadata if metadata is not None else probe_video(self.video_path)

        self.raw_duration = meta["duration"]

        self.fps = meta["fps"] or 30.0

        self.orig_width = meta["width"]

        self.orig_height = meta["height"]



        if aspect_ratio == "9:16":

            if self.orig_width >= 2160 or self.orig_height >= 3840:

                self.width = 2160

                self.height = 3840

            elif self.orig_width >= 1440 or self.orig_height >= 2560:

                self.width = 1440

                self.height = 2560

            elif self.orig_width >= 1080 or self.orig_height >= 1920:

                self.width = 1080

                self.height = 1920

            else:

                self.width = self.orig_width

                self.height = self.orig_height

        elif aspect_ratio == "16:9":

            if self.orig_width >= 3840 or self.orig_height >= 2160:

                self.width = 3840

                self.height = 2160

            elif self.orig_width >= 2560 or self.orig_height >= 1440:

                self.width = 2560

                self.height = 1440

            elif self.orig_width >= 1920 or self.orig_height >= 1080:

                self.width = 1920

                self.height = 1080

            else:

                self.width = self.orig_width

                self.height = self.orig_height

        else:

            self.width = self.orig_width

            self.height = self.orig_height



        self.audio_enhanced = False



        self.asset_id = "asset_" + str(uuid.uuid4())[:8]

        self.asset_duration_us = int(self.raw_duration * 1_000_000)

        acoustic = get_acoustic_settings()

        self.tail_padding_sec = acoustic.get("sentence_tail_padding_sec", 0.45)

        self.lead_in_sec = acoustic.get("lead_in_sec", 0.10)



        # Word tokens from Whisper transcription:

        # [{ id: int, start: float, end: float, word: str, is_deleted: bool, confidence: float }]
        self.words: List[Dict[str, Any]] = []
        # Non-empty only when the creator reordered blocks/sentences: holds a permutation of word IDs.
        self.timeline_order: List[int] = []



        # Silences / Dead-air intervals detected in audio:

        # [{ start: float, end: float, is_deleted: bool }]

        self.silences: List[Dict[str, Any]] = []



        # Subtitle / Caption cues:

        # [{ start: float, end: float, text: str }]

        self.caption_cues: List[Dict[str, Any]] = []

        self.caption_style: str = "one_word_punch"

        self.caption_position_y: float = 0.82

        self.caption_position_x: float = 0.50

        self.caption_custom_styles: Dict[str, Any] = {}
        # SRT STUDIO emphasis phrases: [{word_ids, style, key_word_ids}] (see caption_styler.apply_emphasis_groups)
        self.caption_emphasis_groups: List[Dict[str, Any]] = []
        # Neutral caption-stream state an extension may set; ScriptCut stores it and honours it when packing cues.
        # caption_transcript_words: words re-transcribed from the cut audio (None = use the edit words);
        # caption_seam_word_ids: cue breaks for those words; caption_word_entries: {str(word_id): entry}.
        self.caption_transcript_words: Optional[List[Dict[str, Any]]] = None
        self.caption_seam_word_ids: List[Any] = []
        self.caption_word_entries: Dict[str, str] = {}
        # Default caption style fields (font, colours, box, position). Stored and restored, never read here.
        self.caption_style_fields: Dict[str, Any] = {}



        # Overlays:

        # [{ id: str, path: str, start: float, end: float, x: float, y: float, w: float, h: float }]

        self.overlays: List[Dict[str, Any]] = []



        # Preserved tracks from Drift (e.g. B-roll, Music, SFX)

        self.other_tracks: List[Dict[str, Any]] = []

        self._source_document = None

        self._saved_path = None

        self._saved_hash = None

        self.read_only = False



        # Per-join manual cut points from Transcript Zoom (saved as aiStudio.cutEdges):

        # [{ after_word_id, before_word_id, cut_start, cut_end, source: "user"|"auto" }]

        self.cut_edges: List[Dict[str, Any]] = []

        # Companion screen recording link (saved as aiStudio.companionVideo; never touches other_tracks)
        self.companion_video_path: Optional[str] = None
        self.companion_sync_offset_sec: float = 0.0
        self.companion_mute_audio: bool = True
        self.companion_fps_mode: str = "match_camera"

        # Ordered multi-part timeline segments & B-roll clips (saved as aiStudio.timelineParts / brollClips)
        self.timeline_parts: List[Dict[str, Any]] = []
        self.broll_clips: List[Dict[str, Any]] = []
        # STORY stage (core/story_plan.py): storyline + key words, saved as aiStudio.storyPlan
        self.story_plan: Optional[Dict[str, Any]] = None
        # Dedicated input/save folder chosen at upload/create time (saved as aiStudio.inputProjectDir)
        self.input_project_dir: Optional[str] = None
        # Zero-copy multi-source tracking & proxy preview (saved in aiStudio)
        self.sources: Optional[List[str]] = None
        self.clip_offsets: Optional[List[float]] = None
        self.proxy_path: Optional[str] = None

        # 10 ms dB envelope of the media (not saved; cached next to the .drift as .env.npy)

        self.audio_envelope = None

        self._envelope_tried = False



    # ------------------------------------------------------------------ audio truth

    def get_envelope(self):

        """Envelope of the project media, loaded once; None when the media can't be decoded."""

        if self.audio_envelope is not None or self._envelope_tried:

            return self.audio_envelope

        self._envelope_tried = True

        cache = Path(self._saved_path).with_suffix('.env.npy') if getattr(self, '_saved_path', None) else None

        self.audio_envelope = load_envelope(self.video_path, cache)

        return self.audio_envelope



    def __deepcopy__(self, memo):

        # The envelope is read-only and can be large: share it between undo snapshots.

        clone = self.__class__.__new__(self.__class__)

        memo[id(self)] = clone

        for key, value in self.__dict__.items():

            setattr(clone, key, value if key == 'audio_envelope' else copy.deepcopy(value, memo))

        return clone



    # ------------------------------------------------------------------ sentence / span reordering (SSOT)
    def _source_ordered_words(self) -> List[Dict[str, Any]]:
        """Return source words strictly in chronological camera-time order."""
        return sorted(self.words, key=lambda w: (w['start'], w['end'], w.get('id', 0)))

    def _normalize_timeline_order(self) -> List[int]:
        """Validate timeline_order against current words and collapse [] when chronological."""
        src_words = self._source_ordered_words()
        src_ids = [w['id'] for w in src_words]
        if not src_ids or not getattr(self, 'timeline_order', None):
            self.timeline_order = []
            return src_ids
        valid = set(src_ids)
        seen = set()
        cleaned: List[int] = []
        for wid in self.timeline_order:
            if wid in valid and wid not in seen:
                cleaned.append(wid)
                seen.add(wid)
        for wid in src_ids:
            if wid not in seen:
                cleaned.append(wid)
                seen.add(wid)
        if cleaned == src_ids:
            self.timeline_order = []
        else:
            self.timeline_order = cleaned
        return cleaned

    def is_reordered(self) -> bool:
        """Return True when the timeline playback order differs from chronological source order."""
        self._normalize_timeline_order()
        return bool(self.timeline_order)

    def ordered_words(self) -> List[Dict[str, Any]]:
        """Return transcript words in playback/editorial order."""
        src_words = self._source_ordered_words()
        if not self.is_reordered():
            return src_words
        by_id = {w['id']: w for w in src_words}
        return [by_id[wid] for wid in self.timeline_order if wid in by_id]

    def get_timeline_blocks(self) -> List[Dict[str, Any]]:
        """
        Partition ordered_words() into maximal contiguous source-index runs.
        Adjacent kept words inside the same block share continuous camera audio; seams occur
        only between consecutive blocks.
        """
        src_words = self._source_ordered_words()
        if not src_words:
            return []
        src_pos = {w['id']: idx for idx, w in enumerate(src_words)}
        ordered = self.ordered_words()
        blocks: List[Dict[str, Any]] = []
        cur_words: List[Dict[str, Any]] = []
        for w in ordered:
            if not cur_words:
                cur_words = [w]
            else:
                if src_pos[w['id']] == src_pos[cur_words[-1]['id']] + 1:
                    cur_words.append(w)
                else:
                    first_idx = src_pos[cur_words[0]['id']]
                    last_idx = src_pos[cur_words[-1]['id']]
                    blocks.append({
                        'block_index': len(blocks),
                        'words': cur_words,
                        'word_ids': [bw['id'] for bw in cur_words],
                        'prev_src_word': src_words[first_idx - 1] if first_idx > 0 else None,
                        'next_src_word': src_words[last_idx + 1] if last_idx + 1 < len(src_words) else None,
                    })
                    cur_words = [w]
        if cur_words:
            first_idx = src_pos[cur_words[0]['id']]
            last_idx = src_pos[cur_words[-1]['id']]
            blocks.append({
                'block_index': len(blocks),
                'words': cur_words,
                'word_ids': [bw['id'] for bw in cur_words],
                'prev_src_word': src_words[first_idx - 1] if first_idx > 0 else None,
                'next_src_word': src_words[last_idx + 1] if last_idx + 1 < len(src_words) else None,
            })
        return blocks

    def get_seam_word_ids(self) -> Set[int]:
        """Return word IDs that begin a block right after a move seam (block_index > 0)."""
        seams: Set[int] = set()
        for blk in self.get_timeline_blocks():
            if blk['block_index'] > 0 and blk['words']:
                seams.add(blk['words'][0]['id'])
                first_kept = next((w['id'] for w in blk['words'] if not w.get('is_deleted')), None)
                if first_kept is not None:
                    seams.add(first_kept)
        return seams

    def caption_source_words(self) -> List[Dict[str, Any]]:
        """Word tokens driving the caption cues: re-transcribed caption words if present, else the edit words."""
        fresh = getattr(self, 'caption_transcript_words', None)
        if fresh:
            return list(fresh)
        return self.ordered_words()

    def caption_break_word_ids(self) -> Set[Any]:
        if getattr(self, 'caption_transcript_words', None):
            return set(getattr(self, 'caption_seam_word_ids', []) or [])
        return self.get_seam_word_ids()

    def repack_caption_cues(self) -> List[Dict[str, Any]]:
        """Regenerate caption cues in current playback order, breaking cleanly at move seams."""
        # A cut elsewhere must not erase wording, line breaks or styling on surviving cues.
        def identity(cue):
            return tuple((w.get("id"), w.get("word")) for w in cue.get("words") or [])

        previous = {identity(c): c for c in self.caption_cues or [] if c.get("words")}
        styles = {w["id"]: w["style_fields"] for c in previous.values() for w in c["words"]
                  if w.get("id") is not None and "style_fields" in w}
        self.caption_cues = pack_words_into_cues(
            self.caption_source_words(),
            self.caption_style,
            break_before_word_ids=self.caption_break_word_ids(),
        )
        self.caption_cues = apply_emphasis_groups(
            self.caption_cues, getattr(self, 'caption_emphasis_groups', []), self.caption_style,
            word_entries=getattr(self, 'caption_word_entries', None))
        for cue in self.caption_cues:
            old = previous.get(identity(cue), {})
            if old.get("text_override"):
                cue.update(text=old["text"], text_override=True)
            for field in ("line_breaks", "style_fields"):
                if field in old:
                    cue[field] = copy.deepcopy(old[field])
            for word in cue.get("words") or []:
                if word.get("id") in styles:
                    word["style_fields"] = copy.deepcopy(styles[word["id"]])
        return self.caption_cues

    # --- emphasis phrases (stitching) -------------------------------------------------
    def _emphasis_group_for(self, word_id) -> Optional[Dict[str, Any]]:
        for g in getattr(self, 'caption_emphasis_groups', []) or []:
            if word_id in (g.get('word_ids') or []):
                return g
        return None

    def stitch_emphasis(self, word_ids: List[Any], style: Optional[str] = None,
                        key_word_ids: Optional[List[Any]] = None) -> Dict[str, Any]:
        """Stitch adjacent caption words into one emphasis phrase cue."""
        ids = list(dict.fromkeys(word_ids or []))
        if len(ids) < 2:
            raise ValueError('Select at least two adjacent words to stitch')
        stream = [w.get('id') for c in (self.caption_cues or []) for w in (c.get('words') or [])]
        pos = {wid: i for i, wid in enumerate(stream)}
        if any(wid not in pos for wid in ids):
            raise ValueError('Some selected words are not in the caption stream (cut in PROOF READ?)')
        ids.sort(key=lambda wid: pos[wid])
        if pos[ids[-1]] - pos[ids[0]] + 1 != len(ids):
            raise ValueError('Stitch only adjacent words')
        if style is not None and style not in EMPHASIS_STYLES:
            raise ValueError('Unknown emphasis style')
        chosen = set(ids)
        self.caption_emphasis_groups = [g for g in (self.caption_emphasis_groups or [])
                                        if not chosen.intersection(g.get('word_ids') or [])]
        group = {'word_ids': ids, 'style': style, 'key_word_ids': [k for k in (key_word_ids or []) if k in chosen]}
        by_id = {w.get('id'): w for c in self.caption_cues for w in (c.get('words') or [])}
        words = [by_id[wid] for wid in ids]
        if not group['key_word_ids']:
            group['key_word_ids'] = suggest_key_word_ids(words)
        if not group['style']:
            group['style'] = suggest_emphasis_style(words, group['key_word_ids'])
        self.caption_emphasis_groups.append(group)
        self.caption_cues = apply_emphasis_groups(
            self.caption_cues, self.caption_emphasis_groups, self.caption_style,
            word_entries=getattr(self, 'caption_word_entries', None))
        return {'emphasis_group': group}

    def update_emphasis(self, word_id, style: Optional[str] = None,
                        key_word_ids: Optional[List[Any]] = None,
                        entry_word_id: Any = None, entry: Optional[str] = None,
                        hold: Optional[str] = None) -> Dict[str, Any]:
        g = self._emphasis_group_for(word_id)
        if g is None:
            raise ValueError('That word is not part of an emphasis phrase')
        if style is not None:
            if style not in EMPHASIS_STYLES:
                raise ValueError('Unknown emphasis style')
            g['style'] = style
        if key_word_ids is not None:
            keys = [k for k in key_word_ids if k in set(g['word_ids'])]
            if not keys:
                raise ValueError('Keep at least one key word in the phrase')
            g['key_word_ids'] = keys
        if entry_word_id is not None:
            from scriptcut.engine.caption_styler import KEY_WORD_ENTRIES
            if entry_word_id not in g['word_ids']:
                raise ValueError('That word is not in this phrase')
            we = dict(g.get('word_entries') or {})
            if entry in (None, '', 'style'):
                we.pop(str(entry_word_id), None)
            elif entry in KEY_WORD_ENTRIES:
                we[str(entry_word_id)] = entry
            else:
                raise ValueError('Unknown entry animation')
            g['word_entries'] = we
        if hold is not None:
            from scriptcut.engine.caption_styler import HOLD_OPTIONS
            if hold in ('', 'off'):
                g['hold'] = None
            elif hold in HOLD_OPTIONS:
                g['hold'] = hold
            else:
                raise ValueError('Unknown hold option')
        self.caption_cues = apply_emphasis_groups(
            self.caption_cues, self.caption_emphasis_groups, self.caption_style,
            word_entries=getattr(self, 'caption_word_entries', None))
        return {'emphasis_group': g}

    def _one_word_stream(self) -> bool:
        return int(CAPTION_PRESETS.get(self.caption_style, {}).get("max_words", 1) or 1) <= 1

    def refresh_emphasis_from_cues(self) -> None:
        """One word per cue presets: every caption box holding 2+ words IS an emphasis phrase, and the words typed
        in CAPS inside it are its key words (no CAPS -> a suggested key word, shown in CAPS). Phrases whose words are
        partly cut in PROOF READ stay stored (dormant) and come back when the words are restored."""
        if not self._one_word_stream():
            self.caption_cues = apply_emphasis_groups(
                self.caption_cues, self.caption_emphasis_groups, self.caption_style,
                word_entries=getattr(self, 'caption_word_entries', None))
            return
        old = list(getattr(self, 'caption_emphasis_groups', []) or [])
        by_first = {g['word_ids'][0]: g for g in old if g.get('word_ids')}
        stream = {w.get('id') for c in self.caption_cues for w in (c.get('words') or [])}
        groups, used = [], set()
        for c in self.caption_cues:
            words = c.get('words') or []
            ids = [w.get('id') for w in words]
            if len(ids) < 2:
                continue
            prev = by_first.get(ids[0])
            keys = key_ids_from_text(c)
            if not keys and prev:
                keys = [k for k in prev.get('key_word_ids') or [] if k in set(ids)]
            keys = keys or suggest_key_word_ids(words)
            style = prev.get('style') if prev and prev.get('style') in EMPHASIS_STYLES else suggest_emphasis_style(words, keys)
            entries = {k: v for k, v in ((prev or {}).get('word_entries') or {}).items() if k in {str(x) for x in ids}}
            groups.append({'word_ids': ids, 'style': style, 'key_word_ids': keys, 'word_entries': entries,
                           'hold': (prev or {}).get('hold')})
            used.update(ids)
        for g in old:  # dormant: some words cut in PROOF READ
            ids = g.get('word_ids') or []
            if any(i not in stream for i in ids) and not used.intersection(ids):
                groups.append(g)
        self.caption_emphasis_groups = groups
        self.caption_cues = apply_emphasis_groups(
            self.caption_cues, groups, self.caption_style, word_entries=getattr(self, 'caption_word_entries', None))

    def edit_caption_structure(self, action: str, cue_index: int, caret: int = 0) -> Dict[str, Any]:
        """SRT STUDIO keyboard: 'split' = Enter (words after the cursor go to a new box below),
        'join' = Backspace at the start of a box (it joins the box above)."""
        cues = self.caption_cues or []
        if not 0 <= cue_index < len(cues):
            raise ValueError('Unknown caption')
        cur = cues[cue_index]
        if action == 'split':
            words, text = cur.get('words') or [], cur.get('text', '')
            toks = map_tokens_to_words(text, words)
            after = [k for k, (a, b, t, wi) in enumerate(toks) if b > caret]
            if not after or after[0] == 0:
                raise ValueError('Put the cursor between two words to split')
            cut_at = toks[after[0]][0]
            wsplit = 1 + max([wi for a, b, t, wi in toks[:after[0]] if wi is not None] or [-1])
            if wsplit <= 0 or wsplit >= len(words):
                raise ValueError('Put the cursor between two words to split')
            parts = [(words[:wsplit], text[:cut_at].rstrip()), (words[wsplit:], text[cut_at:].lstrip())]
            new = []
            for ws, tx in parts:
                c = {k: v for k, v in cur.items() if k not in ('emphasis', 'emphasis_style', 'key_word_ids')}
                c.update({'words': ws, 'text': tx or ' '.join(str(w.get('word', '')) for w in ws), 'word_count': len(ws),
                          'start': ws[0].get('start'), 'end': ws[-1].get('end')})
                new.append(c)
            self.caption_cues = cues[:cue_index] + new + cues[cue_index + 1:]
            focus, focus_caret = cue_index + 1, 0
        elif action == 'join':
            if cue_index == 0:
                raise ValueError('This is the first caption')
            prev = cues[cue_index - 1]
            pt = prev.get('text', '').rstrip()
            c = {k: v for k, v in prev.items() if k not in ('emphasis', 'emphasis_style', 'key_word_ids')}
            ws = (prev.get('words') or []) + (cur.get('words') or [])
            c.update({'words': ws, 'text': (pt + ' ' + cur.get('text', '').lstrip()).strip(), 'word_count': len(ws),
                      'start': prev.get('start'), 'end': cur.get('end')})
            self.caption_cues = cues[:cue_index - 1] + [c] + cues[cue_index + 1:]
            focus, focus_caret = cue_index - 1, len(pt) + 1
        else:
            raise ValueError('Unknown caption edit')
        for k, c in enumerate(self.caption_cues):
            c['id'] = k + 1
        self.refresh_emphasis_from_cues()
        return {'focus_index': focus, 'focus_caret': focus_caret}

    def unstitch_emphasis(self, word_id) -> Dict[str, Any]:
        g = self._emphasis_group_for(word_id)
        if g is None:
            raise ValueError('That word is not part of an emphasis phrase')
        self.caption_emphasis_groups = [x for x in self.caption_emphasis_groups if x is not g]
        self.caption_cues = apply_emphasis_groups(
            self.caption_cues, self.caption_emphasis_groups, self.caption_style,
            word_entries=getattr(self, 'caption_word_entries', None))
        return {'unstitched_word_ids': g['word_ids']}

    @staticmethod
    def _cue_word_key(w: Dict[str, Any]):
        return (w.get('id'), str(w.get('word', '')), round(float(w.get('start') or 0.0), 3), round(float(w.get('end') or 0.0), 3))

    def caption_cues_in_sync(self) -> bool:
        """True when the caption cues hold exactly the PROOF READ kept words, in playback order, with current text/timing.
        Manual SRT STUDIO line layouts stay valid as long as the words beneath them have not changed."""
        kept = [self._cue_word_key(w) for w in self.caption_source_words() if not w.get('is_deleted')]
        in_cues = [self._cue_word_key(x) for c in (self.caption_cues or []) for x in (c.get('words') or [])]
        return kept == in_cues

    def sync_caption_cues(self) -> bool:
        """Rebuild the caption stream from PROOF READ when it is stale. Returns True when it was rebuilt."""
        if self.caption_cues and self.caption_cues_in_sync():
            return False
        self.repack_caption_cues()
        return True

    def move_words_span(self, word_ids: List[int], target_word_id: int, position: str = 'before') -> Dict[str, Any]:
        """Cut and move a contiguous span of words before or after target_word_id in timeline order."""
        if position not in ('before', 'after'):
            raise ValueError("position must be 'before' or 'after'")
        if not word_ids:
            raise ValueError('Select one or more words to move')
        req_unique = list(dict.fromkeys(int(wid) for wid in word_ids))
        by_id = {w['id']: w for w in self.words}
        if any(wid not in by_id for wid in req_unique):
            raise ValueError('Selection contains an unknown word')
        if target_word_id not in by_id:
            raise ValueError('Unknown target word')
        if target_word_id in req_unique:
            raise ValueError('Target position cannot be inside the moved selection')

        order = self._normalize_timeline_order()
        pos_map = {wid: idx for idx, wid in enumerate(order)}
        indices = sorted(pos_map[wid] for wid in req_unique)
        if indices[-1] - indices[0] + 1 != len(req_unique):
            raise ValueError('Selected words must be contiguous in the transcript to move together')

        min_i, max_i = indices[0], indices[-1]
        moved_slice = order[min_i:max_i + 1]
        remaining = order[:min_i] + order[max_i + 1:]
        target_idx = remaining.index(target_word_id) + (1 if position == 'after' else 0)
        remaining[target_idx:target_idx] = moved_slice

        self.timeline_order = remaining
        self._normalize_timeline_order()
        self.prune_cut_edges()
        self.repack_caption_cues()
        return {
            'moved_word_ids': moved_slice,
            'is_reordered': self.is_reordered(),
            'block_count': len(self.get_timeline_blocks()),
        }

    def reset_timeline_order(self) -> Dict[str, Any]:
        """Restore chronological source order while keeping existing word/silence cuts intact."""
        self.timeline_order = []
        self.prune_cut_edges()
        self.repack_caption_cues()
        return {
            'is_reordered': False,
            'block_count': 1 if self.words else 0,
        }

    # ------------------------------------------------------------------ media relinking
    def relink_media(
        self,
        new_path: str,
        part_index: Optional[int] = None,
        role: str = "camera",
    ) -> Dict[str, Any]:
        """Relink missing or proxy media to a high-res raw camera file.

        Preserves 100% of word deletions, pauses, cuts, sentence order, and captions.
        """
        p = Path(str(new_path).strip().strip('"').strip("'")).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Media file not found: {new_path}")

        meta = probe_video(str(p))
        new_dur = float(meta.get("duration", 0.0))
        new_w = int(meta.get("width", self.width))
        new_h = int(meta.get("height", self.height))
        new_fps = float(meta.get("fps", self.fps))

        parts = getattr(self, "timeline_parts", []) or []
        previous_source = self.video_path
        updated_part = None

        if part_index is not None and parts and 0 <= part_index < len(parts):
            target_part = parts[part_index]
            if role == "screen":
                target_part["screen_path"] = str(p)
                target_part["screen_filename"] = p.name
                target_part["scr_width"] = new_w
                target_part["scr_height"] = new_h
                target_part["scr_fps"] = new_fps
                target_part["scr_raw_duration"] = new_dur
            else:
                target_part["camera_path"] = str(p)
                target_part["camera_filename"] = p.name
                target_part["cam_spec"] = meta
                target_part["cam_raw_duration"] = new_dur
                if getattr(self, "sources", None) and 0 <= part_index < len(self.sources):
                    self.sources[part_index] = str(p)
                if part_index == 0 and len(parts) == 1:
                    self.video_path = str(p)
                    self.width = new_w
                    self.height = new_h
                    self.fps = new_fps
                    if new_dur > 0:
                        self.raw_duration = new_dur
            updated_part = copy.deepcopy(target_part)
        else:
            self.video_path = str(p)
            self.width = new_w
            self.height = new_h
            self.fps = new_fps
            if new_dur > 0:
                self.raw_duration = new_dur
            if parts and len(parts) >= 1:
                parts[0]["camera_path"] = str(p)
                parts[0]["camera_filename"] = p.name
                if new_dur > 0:
                    parts[0]["cam_raw_duration"] = new_dur

        self.is_proxy = False
        self.master_video_path = str(p)
        if role == "camera" and self.video_path != previous_source and len(parts) <= 1 and len(self.sources or []) <= 1:
            self.sources = [str(p)]

        # Update source asset in document
        if hasattr(self, "_source_document") and isinstance(self._source_document, dict):
            assets = self._source_document.get("assets", [])
            if assets and isinstance(assets[0], dict):
                assets[0]["path"] = str(p)
                assets[0]["width"] = new_w
                assets[0]["height"] = new_h
                assets[0]["fps"] = new_fps
                if new_dur > 0:
                    assets[0]["durationUs"] = int(new_dur * 1_000_000)

        # Invalidate cached envelope if it was loaded from old media
        self.audio_envelope = None

        return {
            "success": True,
            "relinked_path": str(p),
            "filename": p.name,
            "width": new_w,
            "height": new_h,
            "fps": new_fps,
            "duration": new_dur,
            "part_index": part_index,
            "role": role,
            "updated_part": updated_part,
        }

    def append_transcript_media(
        self,
        new_master_path: str,
        new_words: List[Dict[str, Any]],
        new_silences: List[Dict[str, Any]],
        offset_sec: float,
        new_duration: float,
        new_meta: Optional[Dict[str, Any]] = None,
        appended_clips: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Append new clip media and its Whisper transcript to the end of an edited project.

        Strictly preserves 100% of earlier word deletions, silences, nudges, cut edges,
        reordered timeline blocks (`timeline_order`), emphasis groups, and story marks.
        """
        p = Path(str(new_master_path).strip().strip('"').strip("'")).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Combined master media not found: {new_master_path}")

        meta = new_meta or {}
        new_w = int(meta.get("width") or self.width)
        new_h = int(meta.get("height") or self.height)
        new_fps = float(meta.get("fps") or self.fps)
        total_dur = max(float(new_duration or 0.0), float(offset_sec or 0.0))

        was_reordered = self.is_reordered()
        next_word_id = max((int(w.get("id", 0)) for w in self.words), default=0) + 1
        next_sil_id = max((int(s.get("id", 0)) for s in self.silences), default=0) + 1
        base_clip_idx = max((int(w.get("clip_index", 0)) for w in self.words), default=-1) + 1

        clips = list(appended_clips or [])
        added_words: List[Dict[str, Any]] = []
        prev_end = max((float(w.get("end", 0.0)) for w in self.words), default=0.0)

        for raw_w in (new_words or []):
            w_start = round(max(prev_end, float(raw_w.get("start", 0.0)) + float(offset_sec)), 3)
            w_end = round(max(w_start + 0.02, float(raw_w.get("end", 0.0)) + float(offset_sec)), 3)
            prev_end = w_end

            clip_rel_idx = 0
            clip_src_path = None
            clip_start = round(float(raw_w.get("start", 0.0)), 3)
            clip_end = round(float(raw_w.get("end", 0.0)), 3)
            for ci, c_info in enumerate(clips):
                rs = float(c_info.get("raw_start", offset_sec))
                re_t = float(c_info.get("raw_end", total_dur))
                if w_start >= rs - 0.02 and (w_start < re_t + 0.02 or ci == len(clips) - 1):
                    clip_rel_idx = ci
                    clip_src_path = c_info.get("path")
                    clip_start = round(max(0.0, w_start - rs), 3)
                    clip_end = round(max(clip_start + 0.02, w_end - rs), 3)
                    break

            nw = {
                "id": next_word_id,
                "start": w_start,
                "end": w_end,
                "word": str(raw_w.get("word", "")).strip(),
                "is_deleted": False,
                "confidence": float(raw_w.get("confidence", 0.95)),
                "clip_index": base_clip_idx + clip_rel_idx,
                "clip_start": clip_start,
                "clip_end": clip_end,
            }
            if clip_src_path:
                nw["source_path"] = clip_src_path
            if nw["word"]:
                added_words.append(nw)
                next_word_id += 1

        # Re-target any previous tail cut edge (last_word, None) so it never eats the appended words
        if added_words and getattr(self, "cut_edges", None):
            first_new_id = added_words[0]["id"]
            first_new_start = added_words[0]["start"]
            updated_edges = []
            for edge in self.cut_edges:
                if edge.get("before_word_id") is None and edge.get("after_word_id") is not None:
                    clamped_end = round(min(float(edge.get("cut_end", offset_sec)), first_new_start), 3)
                    if clamped_end > float(edge.get("cut_start", 0.0)) + 0.015:
                        new_edge = copy.deepcopy(edge)
                        new_edge["before_word_id"] = first_new_id
                        new_edge["cut_end"] = clamped_end
                        updated_edges.append(new_edge)
                else:
                    updated_edges.append(edge)
            self.cut_edges = updated_edges

        # Append shifted words
        self.words.extend(added_words)

        # Append shifted silences without touching existing silences
        added_silences: List[Dict[str, Any]] = []
        for raw_s in (new_silences or []):
            s_start = round(float(raw_s.get("start", 0.0)) + float(offset_sec), 3)
            s_end = round(float(raw_s.get("end", 0.0)) + float(offset_sec), 3)
            if s_end > s_start + 0.05:
                added_silences.append({
                    "id": next_sil_id,
                    "start": s_start,
                    "end": s_end,
                    "duration": round(s_end - s_start, 3),
                    "is_deleted": False,
                })
                next_sil_id += 1
        self.silences.extend(added_silences)

        # Preserve any existing sentence reordering and append new word IDs at the end
        if was_reordered and added_words:
            self.timeline_order.extend(w["id"] for w in added_words)
            self._normalize_timeline_order()

        # If already a multi-part project, append new part entries so _PARTS export stays 1:1 synced
        if getattr(self, "timeline_parts", None) and clips:
            for c_info in clips:
                part_i = len(self.timeline_parts)
                c_dur = float(c_info.get("duration", 0.0))
                self.timeline_parts.append({
                    "part_index": part_i,
                    "part_type": "camera_only",
                    "label": f"Part {part_i + 1} (Appended)",
                    "raw_start": float(c_info.get("raw_start", offset_sec)),
                    "raw_end": float(c_info.get("raw_end", total_dur)),
                    "raw_duration": c_dur,
                    "camera_path": c_info.get("path"),
                    "camera_filename": c_info.get("filename"),
                    "cam_trim_start": 0.0,
                    "cam_trim_end": c_dur,
                    "cam_raw_duration": c_dur,
                    "screen_path": None,
                    "screen_filename": None,
                    "scr_trim_start": 0.0,
                    "scr_trim_end": 0.0,
                    "scr_raw_duration": 0.0,
                    "scr_width": 0,
                    "scr_height": 0,
                    "scr_fps": 0.0,
                    "scr_has_audio": False,
                    "sync_offset_sec": 0.0,
                    "mute_audio": True,
                })

        # Update master video reference & metadata
        self.video_path = str(p)
        self.width = new_w
        self.height = new_h
        self.fps = new_fps
        self.raw_duration = total_dur
        self.audio_envelope = None
        self._envelope_tried = False

        if hasattr(self, "_source_document") and isinstance(self._source_document, dict):
            assets = self._source_document.get("assets", [])
            if assets and isinstance(assets[0], dict):
                assets[0]["path"] = str(p)
                assets[0]["width"] = new_w
                assets[0]["height"] = new_h
                assets[0]["fps"] = new_fps
                assets[0]["durationUs"] = int(total_dur * 1_000_000)

        # Fill any inter-clip speech gap chip cleanly & repack captions (keeping emphasis groups!)
        self.ensure_speech_gap_silences(min_gap=0.15)
        self.repack_caption_cues()

        return {
            "success": True,
            "appended_words_count": len(added_words),
            "appended_silences_count": len(added_silences),
            "first_appended_word_id": added_words[0]["id"] if added_words else None,
            "offset_sec": round(float(offset_sec), 3),
            "new_duration": round(total_dur, 3),
            "master_path": str(p),
        }

    # ------------------------------------------------------------------ manual cut edges
    def _kept_pairs(self):
        """Neighbouring kept-word pairs, plus (None, first) for the reel's head cut and (last, None) for its tail."""
        if not self.is_reordered():
            kept = sorted((w for w in self.words if not w.get('is_deleted')), key=lambda w: (w['start'], w['end']))
            pairs = {(a['id'], b['id']) for a, b in zip(kept, kept[1:])}
            if kept:
                pairs |= {(None, kept[0]['id']), (kept[-1]['id'], None)}
            return pairs

        pairs = set()
        blocks = self.get_timeline_blocks()
        for blk in blocks:
            kept_b = [w for w in blk['words'] if not w.get('is_deleted')]
            if not kept_b:
                continue
            pairs |= {(a['id'], b['id']) for a, b in zip(kept_b, kept_b[1:])}
            if blk['block_index'] == 0 and blk['prev_src_word'] is None:
                pairs.add((None, kept_b[0]['id']))
            if blk['block_index'] == len(blocks) - 1 and blk['next_src_word'] is None:
                pairs.add((kept_b[-1]['id'], None))
        return pairs



    def set_cut_edge(self, after_word_id: Optional[int], before_word_id: Optional[int], cut_start: float,

                     cut_end: float, source: str = 'user') -> None:

        if (after_word_id, before_word_id) not in self._kept_pairs():

            raise ValueError('Those two words are not neighbouring kept words')

        if not cut_start < cut_end:

            raise ValueError('Cut start must be before cut end')

        by_id = {w['id']: w for w in self.words}

        # lo is the end of after_word (earliest cut start without eating after_word)

        lo = by_id[after_word_id]['end'] if after_word_id is not None else 0.0

        # hi is the start of before_word (latest cut end without eating before_word)

        hi = by_id[before_word_id]['start'] if before_word_id is not None else float(self.raw_duration)

        safe_start = round(max(float(cut_start), lo), 3)

        safe_end = round(min(float(cut_end), hi), 3)

        if safe_start >= safe_end:

            if hi > lo + 0.015:

                safe_start = round(lo, 3)

                safe_end = round(lo + 0.015, 3)

            else:

                raise ValueError('Cut range is invalid or overlaps kept words')

        self.clear_cut_edge(after_word_id, before_word_id)

        self.cut_edges.append({'after_word_id': after_word_id, 'before_word_id': before_word_id,

                               'cut_start': safe_start, 'cut_end': safe_end,

                               'source': source})



    def clear_cut_edge(self, after_word_id: int, before_word_id: int) -> bool:

        before = len(self.cut_edges)

        self.cut_edges = [e for e in self.cut_edges

                          if (e['after_word_id'], e['before_word_id']) != (after_word_id, before_word_id)]

        return len(self.cut_edges) != before



    @staticmethod
    def _struck_word_cut(c_start: float, c_end: float, deleted_between, gap_start: float, gap_end: float, db):
        """A struck word is removed WHOLE (creator, 2026-11-13). The lead-out floor after the previous kept word and
        the lead-in before the next one exist to keep breath / consonant decay in SILENCE; they must never keep
        audio inside a struck word that touches them ("and |also| reboot", "myself. |And| trust"). The cut is
        widened to the struck words' own edges (snapped to the quietest 10 ms frame within ~30 ms), never past
        the kept words (gap_start / gap_end), so kept speech is still never touched."""
        if not deleted_between:
            return c_start, c_end
        del_s = min(float(w["start"]) for w in deleted_between)
        del_e = max(float(w["end"]) for w in deleted_between)
        if del_s < c_start:
            s = del_s
            if db is not None:
                s = quietest_point(db, del_s, 0.03, lo=max(gap_start, del_s - 0.03), hi=min(del_s + 0.02, c_start))
            c_start = max(gap_start, min(c_start, s))
        if del_e > c_end:
            e = del_e
            if db is not None:
                e = quietest_point(db, del_e, 0.03, lo=max(del_e - 0.02, c_end), hi=min(gap_end, del_e + 0.03))
            c_end = min(gap_end, max(c_end, e))
        return c_start, c_end

    def refine_protected_word_ids(self) -> Set[Any]:
        """Words "Refine word timing" must not move, so hand-cleaned cuts stay exactly as the creator left them
        (also for edits made before timing_locked existed): every cut word, every kept word touching a cut
        (source order), and both words of every manual cut point (Transcript Zoom cutEdges)."""
        src = self._source_ordered_words()
        protected: Set[Any] = set()
        for i, w in enumerate(src):
            if w.get('is_deleted'):
                protected.add(w.get('id'))
                for j in (i - 1, i + 1):
                    if 0 <= j < len(src) and not src[j].get('is_deleted'):
                        protected.add(src[j].get('id'))
        for e in getattr(self, 'cut_edges', []) or []:
            protected.add(e.get('after_word_id'))
            protected.add(e.get('before_word_id'))
        protected.discard(None)
        return protected

    def refine_timing_keep_cuts(self, db, refine_fn) -> Dict[str, Any]:
        """Run "Refine word timing" with a hard guarantee: the kept / cut audio stays EXACTLY as the creator left it.
        Words near any cut point are protected; if a refined edge would still move a cut, the words around that
        cut are protected too and the pass is re-run; if that never converges, nothing changes at all."""
        orig = {w.get('id'): (w['start'], w['end']) for w in self.words}
        orig_sil = copy.deepcopy(self.silences)
        base = self.compute_keep_segments()

        def same(a, b):
            return len(a) == len(b) and all(abs(x['start'] - y['start']) < 5e-4 and abs(x['end'] - y['end']) < 5e-4
                                            for x, y in zip(a, b))

        def restore():
            for w in self.words:
                w['start'], w['end'] = orig[w.get('id')]
            self.silences = copy.deepcopy(orig_sil)

        def near(points, pad):
            pts = sorted(points)
            out = set()
            import bisect
            for w in self.words:
                k = bisect.bisect_left(pts, w['start'] - pad)
                if k < len(pts) and pts[k] <= w['end'] + pad:
                    out.add(w.get('id'))
            return out

        protected = self.refine_protected_word_ids()
        protected |= near([e for c in self.compute_cut_intervals() for e in (c['start'], c['end'])], 0.6)
        for _ in range(8):
            restore()
            moved = refine_fn(self.words, db, skip_ids=protected)
            self.ensure_speech_gap_silences()
            now = self.compute_keep_segments()
            if same(now, base):
                return {'moved': len(moved), 'protected': len(protected)}
            pts = [e for k in base for e in (k['start'], k['end'])] + [e for k in now for e in (k['start'], k['end'])]
            grown = protected | near(pts, 1.0)
            if grown == protected:
                break
            protected = grown
        restore()
        return {'moved': 0, 'protected': len(protected), 'skipped': True}

    def prune_cut_edges(self) -> List[Dict[str, Any]]:

        """Drop edges whose two words are no longer neighbouring kept words."""

        pairs = self._kept_pairs()

        dropped = [e for e in self.cut_edges if (e['after_word_id'], e['before_word_id']) not in pairs]

        self.cut_edges = [e for e in self.cut_edges if (e['after_word_id'], e['before_word_id']) in pairs]

        return dropped



    def set_transcript(self, words: List[Dict[str, Any]], silences: Optional[List[Dict[str, Any]]] = None):
        """Set initial Whisper words and silence intervals with acoustic pause harmonization."""
        self.words = words
        self.timeline_order = []

        if silences:

            self.words = harmonize_words_with_acoustic_silences(self.words, silences)

            self.silences = silences

        self.ensure_speech_gap_silences(min_gap=0.15, acoustic_silences=silences)



    def harmonize_project_pauses(self, acoustic_silences: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:

        """

        Harmonizes current project words with acoustic silences from media.

        Detects true acoustic dead-air, frees trapped pauses from bloated words,

        regenerates speech gap silences, and re-packs caption cues.

        """

        if not self.words:

            return {"restored_pauses": 0, "total_silences": 0}



        silences = acoustic_silences

        if not silences and getattr(self, "video_path", None) and Path(self.video_path).is_file():

            from scriptcut.engine.transcriber import AudioTranscriber

            silences = AudioTranscriber.detect_acoustic_silences(self.video_path)



        prev_count = len(self.silences) if self.silences else 0

        if silences:

            self.words = harmonize_words_with_acoustic_silences(self.words, silences)

        self.ensure_speech_gap_silences(min_gap=0.15, acoustic_silences=silences)

        self.repack_caption_cues()

        new_count = len(self.silences)

        return {

            "restored_pauses": max(0, new_count - prev_count),

            "total_silences": new_count

        }



    def ensure_speech_gap_silences(self, min_gap: float = 0.15, acoustic_silences: Optional[List[Dict[str, Any]]] = None):

        """

        Guarantees that all speech gaps between spoken words (>= min_gap) are present as silence tokens.

        Preserves any existing is_deleted user decisions.

        """

        if not self.words:

            return

        

        sorted_words = sorted(self.words, key=lambda w: (w["start"], w["end"]))

        

        # Enforce chronological monotonicity across adjacent words

        for i in range(len(sorted_words) - 1):

            if sorted_words[i]["end"] > sorted_words[i+1]["start"]:

                sorted_words[i]["end"] = round(sorted_words[i+1]["start"], 3)

                if sorted_words[i]["end"] < sorted_words[i]["start"] + 0.04:

                    sorted_words[i]["start"] = round(sorted_words[i]["end"] - 0.04, 3)

                

        cut_intervals = []

        word_cut_intervals = []

        for s in (self.silences or []):

            if s.get("is_deleted"):

                cut_intervals.append((float(s["start"]), float(s["end"])))

                if s.get("deleted_with_words"):

                    word_cut_intervals.append((float(s["start"]), float(s["end"])))

                

        def was_cut(start, end):

            return any(max(cs, start) < min(ce, end) - 0.05 for cs, ce in cut_intervals)

        def was_deleted_with_words(start, end):

            return any(max(cs, start) < min(ce, end) - 0.05 for cs, ce in word_cut_intervals)



        new_silences = []

        

        # 1. Initial leading dead air before first word

        if sorted_words[0]["start"] >= min_gap:

            s_start = 0.0

            s_end = round(sorted_words[0]["start"], 3)

            sil_entry = {

                "start": s_start,

                "end": s_end,

                "duration": round(s_end - s_start, 2),

                "is_deleted": was_cut(s_start, s_end),

                "kind": "silence"

            }

            if sil_entry["is_deleted"] and was_deleted_with_words(s_start, s_end):

                sil_entry["deleted_with_words"] = True

            new_silences.append(sil_entry)

            

        # 2. Inter-word speech pauses

        for i in range(len(sorted_words) - 1):

            w1 = sorted_words[i]

            w2 = sorted_words[i + 1]

            gap = round(w2["start"] - w1["end"], 3)

            if gap >= min_gap:

                s_start = round(w1["end"], 3)

                s_end = round(w2["start"], 3)

                sil_entry = {

                    "start": s_start,

                    "end": s_end,

                    "duration": round(s_end - s_start, 2),

                    "is_deleted": was_cut(s_start, s_end),

                    "kind": "breath" if gap < 0.35 else "silence"

                }

                if sil_entry["is_deleted"] and was_deleted_with_words(s_start, s_end):

                    sil_entry["deleted_with_words"] = True

                new_silences.append(sil_entry)

                

        # 3. Trailing dead air after last word: only if acoustic silence was detected at the end

        if self.raw_duration and (self.raw_duration - sorted_words[-1]["end"] >= min_gap):

            has_trailing = any(s["start"] >= sorted_words[-1]["end"] - 0.10 for s in (self.silences or []))

            if has_trailing:

                s_start = round(sorted_words[-1]["end"], 3)

                s_end = round(self.raw_duration, 3)

                sil_entry = {

                    "start": s_start,

                    "end": s_end,

                    "duration": round(s_end - s_start, 2),

                    "is_deleted": was_cut(s_start, s_end),

                    "kind": "silence"

                }

                if sil_entry["is_deleted"] and was_deleted_with_words(s_start, s_end):

                    sil_entry["deleted_with_words"] = True

                new_silences.append(sil_entry)



        self.silences = new_silences



    def _auto_detect_silences(self):

        """Detect gaps between words longer than 0.4s as silences."""

        self.silences = []

        if not self.words:

            return

        last_end = 0.0

        for w in self.words:

            gap = w["start"] - last_end

            if gap >= 0.4:

                self.silences.append({

                    "start": round(last_end, 3),

                    "end": round(w["start"], 3),

                    "is_deleted": False

                })

            last_end = w["end"]

        if self.raw_duration - last_end >= 0.4:

            self.silences.append({

                "start": round(last_end, 3),

                "end": round(self.raw_duration, 3),

                "is_deleted": False

            })



    def cut_words(self, word_ids: List[int], should_delete: bool = True):

        """Toggle deletion for given word ids and remove/restore spanned/attached silences on sentence or multi-word cuts."""

        id_set = set(word_ids)

        for w in self.words:

            if w.get("id") in id_set:

                w["is_deleted"] = should_delete

                if not should_delete:

                    w.pop("delete_reason", None)

        ordered = self._source_ordered_words()

        if not ordered or not self.silences:

            return

        def _ends_sentence(word_obj: Dict[str, Any]) -> bool:

            txt = str(word_obj.get("word", "")).strip()

            return txt.endswith((".", "?", "!", "…"))

        n = len(ordered)

        word_run_bounds: Dict[int, Any] = {}

        idx = 0

        while idx < n:

            if ordered[idx].get("is_deleted"):

                r_start = idx

                while idx < n and ordered[idx].get("is_deleted"):

                    idx += 1

                r_end = idx - 1

                run_ids = {ordered[k].get("id") for k in range(r_start, r_end + 1)}

                bounds = (r_start, r_end, run_ids)

                for k in range(r_start, r_end + 1):

                    word_run_bounds[k] = bounds

            else:

                idx += 1

        def is_span_or_sentence(w_idx: Optional[int]) -> bool:

            if w_idx is None or w_idx not in word_run_bounds:

                return False

            rs, re_idx, _ = word_run_bounds[w_idx]

            if (re_idx - rs + 1) >= 2:

                return True

            return _ends_sentence(ordered[rs]) and (rs == 0 or _ends_sentence(ordered[rs - 1]))

        word_mids = [0.5 * (float(w["start"]) + float(w["end"])) for w in ordered]

        for s in self.silences:

            s_start = float(s["start"])

            s_end = float(s["end"])

            s_mid = 0.5 * (s_start + s_end)

            if s_end <= float(ordered[0]["start"]) + 0.05:

                left_idx, right_idx = None, 0

            elif s_start >= float(ordered[-1]["end"]) - 0.05:

                left_idx, right_idx = n - 1, None

            else:

                left_idx = None

                for k in range(n):

                    if word_mids[k] <= s_mid:

                        left_idx = k

                    else:

                        break

                right_idx = (left_idx + 1) if left_idx is not None else 0

                if right_idx >= n:

                    right_idx = None

            is_left_del = left_idx is not None and bool(ordered[left_idx].get("is_deleted"))

            is_right_del = right_idx is not None and bool(ordered[right_idx].get("is_deleted"))

            enclosing_deleted = [

                w for w in ordered

                if w.get("is_deleted") and float(w["start"]) - 0.01 <= s_start and s_end <= float(w["end"]) + 0.01

            ]

            owned = (

                bool(enclosing_deleted)

                or (is_left_del and is_right_del)

                or (is_left_del and is_span_or_sentence(left_idx))

                or (left_idx is None and is_right_del and is_span_or_sentence(right_idx))

            )

            touching_ids: Set[Any] = {w.get("id") for w in enclosing_deleted}

            if is_left_del and left_idx in word_run_bounds:

                touching_ids |= word_run_bounds[left_idx][2]

            if is_right_del and right_idx in word_run_bounds:

                touching_ids |= word_run_bounds[right_idx][2]

            if should_delete:

                if owned and (touching_ids & id_set) and not s.get("is_deleted"):

                    s["is_deleted"] = True

                    s["deleted_with_words"] = True

            else:

                if s.get("deleted_with_words") and not owned:

                    s["is_deleted"] = False

                    s.pop("deleted_with_words", None)



    def cut_silences(self, min_duration: float = 0.75, preserve_sentence_pauses: bool = True):

        """Cut detected silences/pauses >= min_duration (default 0.75s so gaps <= 0.7s stay kept), preserving natural sentence-ending breathing room if requested."""

        for s in self.silences:

            dur = round(float(s["end"]) - float(s["start"]), 3)

            if dur >= min_duration:

                if preserve_sentence_pauses:

                    prev_words = [w for w in self.words if not w.get("is_deleted") and w["end"] <= s["start"] + 0.15]

                    if prev_words:

                        last_w = prev_words[-1]

                        text = str(last_w.get("word", "")).strip()

                        # If word ends sentence (., !, ?, …) and pause is moderate (<= 1.2s), keep it as a natural breath pause!

                        if any(text.endswith(p) for p in [".", "?", "!", "…"]) and dur <= 1.2:

                            continue

                s["is_deleted"] = True

                s.pop("deleted_with_words", None)



    def update_word_text(self, word_id: int, text: str):

        """Correct transcript text without changing its source timing or edits."""

        text = text.strip()

        if not text or len(text) > 500:

            raise ValueError('Enter between 1 and 500 characters')

        word = next((word for word in self.words if word.get('id') == word_id), None)

        if word is None:

            raise ValueError('Unknown word')

        if word['word'] != text:

            word.setdefault('original_word', word['word'])

            word['word'] = text



    def nudge_word_boundary(self, word_id: int, edge: str, delta_frames: int, fps: float = 30.0):

        """

        Nudge the start or end boundary of a word by +/- delta_frames (1 frame = 1/fps sec).

        Automatically respects non-inverting monotonicity and recalculates inter-word pauses.

        """

        if fps <= 0:

            fps = 30.0

        delta_sec = delta_frames / float(fps)



        word = next((w for w in self.words if w.get('id') == word_id), None)

        if word is None:

            raise ValueError(f"Unknown word id: {word_id}")



        edge = edge.lower().strip()

        if edge not in ('start', 'end'):

            raise ValueError("Edge must be 'start' or 'end'")



        sorted_words = sorted(self.words, key=lambda w: (w["start"], w["end"]))

        idx = next((i for i, w in enumerate(sorted_words) if w.get('id') == word_id), -1)



        prev_w = sorted_words[idx - 1] if idx > 0 else None

        next_w = sorted_words[idx + 1] if idx < len(sorted_words) - 1 else None



        min_word_duration = 0.040  # minimum 40ms duration for a word



        if edge == 'start':

            new_start = round(word["start"] + delta_sec, 3)

            new_start = max(0.0, new_start)

            new_start = min(new_start, round(word["end"] - min_word_duration, 3))

            if prev_w:

                new_start = max(new_start, round(prev_w["start"] + min_word_duration, 3))

                if new_start < prev_w["end"]:

                    prev_w["end"] = new_start

            word["start"] = new_start

        elif edge == 'end':

            new_end = round(word["end"] + delta_sec, 3)

            new_end = max(new_end, round(word["start"] + min_word_duration, 3))

            if self.raw_duration and self.raw_duration > 0:

                new_end = min(new_end, round(self.raw_duration, 3))

            if next_w:

                new_end = min(new_end, round(next_w["end"] - min_word_duration, 3))

                if new_end > next_w["start"]:

                    next_w["start"] = new_end

            word["end"] = new_end



        # Hand-set timing: "Refine word timing" (core/word_timing.py) never moves this word.

        word["timing_locked"] = True



        # Recalculate speech gap silences between words

        self.ensure_speech_gap_silences()

    def set_words_camera_angle(self, word_ids: List[int], angle: Optional[str] = "angle2") -> Dict[str, Any]:
        """Tag words with camera angle ('angle1', 'angle2', or None). Dialogue audio strictly remains on Angle 1 master."""
        id_set = {int(wid) for wid in word_ids}
        target_angle = str(angle).lower().strip() if angle else None
        if target_angle not in ("angle1", "angle2", None):
            target_angle = "angle2"
        updated = 0
        for w in self.words:
            if int(w.get("id", -1)) in id_set:
                if target_angle is not None:
                    w["angle"] = target_angle
                else:
                    w.pop("angle", None)
                updated += 1
        return {"updated_count": updated, "angle": target_angle, "audio_source": "angle1"}

    def toggle_words_camera_angle(self, word_ids: List[int]) -> Dict[str, Any]:
        """Toggle camera angle between angle1 and angle2 for given words, strictly preserving Angle 1 audio."""
        id_set = {int(wid) for wid in word_ids}
        target_words = [w for w in self.words if int(w.get("id", -1)) in id_set]
        has_angle2 = any(w.get("angle") == "angle2" for w in target_words)
        new_angle = "angle1" if has_angle2 else "angle2"
        for w in target_words:
            w["angle"] = new_angle
        return {"updated_count": len(target_words), "angle": new_angle, "audio_source": "angle1"}

    def set_part_camera_angle(self, part_index: int, angle: str) -> Dict[str, Any]:
        """Set default camera angle for an entire timeline part, strictly preserving Angle 1 studio microphone audio."""
        parts = getattr(self, "timeline_parts", []) or []
        target_angle = str(angle).lower().strip()
        if target_angle not in ("angle1", "angle2"):
            target_angle = "angle1"
        for p in parts:
            if int(p.get("part_index", -1)) == int(part_index):
                p["active_angle"] = target_angle
                p["audio_source"] = "angle1"
                return {"part_index": int(part_index), "active_angle": target_angle, "audio_source": "angle1"}
        raise ValueError(f"Part index {part_index} not found")




    def restore_all(self):

        """Restore all deleted words and silences."""

        for w in self.words:

            w["is_deleted"] = False

            w.pop("delete_reason", None)

        for s in self.silences:

            s["is_deleted"] = False

            s.pop("deleted_with_words", None)



    def detect_repeated_takes(self) -> List[Dict[str, Any]]:

        """

        Detect duplicate sentences, false starts, and repeated takes.

        In spoken recordings, creators often stumble and restart a sentence.

        Identifies when take A and take B share the same opening words/thought,

        and returns take A as a suggestion requiring explicit approval.

        """

        if not self.words:

            return []



        # Group words into sentence / speech clauses

        sentences = []

        current_clause = []



        for i, w in enumerate(self.words):

            current_clause.append(w)

            ends_punc = w["word"].rstrip().endswith((".", "!", "?"))

            has_pause = False

            if i < len(self.words) - 1:

                if self.words[i + 1]["start"] - w["end"] >= 0.5:

                    has_pause = True

            if ends_punc or has_pause or i == len(self.words) - 1:

                if current_clause:

                    sentences.append(current_clause)

                    current_clause = []



        repeated_takes = []

        CONTRACTION_STEMS = {

            "im": "i", "ive": "i", "id": "i", "ill": "i",

            "youre": "you", "youve": "you", "youd": "you", "youll": "you",

            "were": "we", "weve": "we",

            "theyre": "they", "theyve": "they",

            "hes": "he", "shes": "she",

            "its": "it", "thats": "that",

            "theres": "there", "whats": "what",

            "dont": "do", "doesnt": "does", "didnt": "did",

            "cant": "can", "couldnt": "could",

            "wont": "will", "wouldnt": "would",

            "havent": "have", "hasnt": "has", "hadnt": "had",

        }

        def clean_text(tokens):

            raw = " ".join(t["word"] for t in tokens).lower()

            words = [re.sub(r"[^\w]", "", w) for w in raw.split()]

            return " ".join(CONTRACTION_STEMS.get(w, w) for w in words if w)



        for i in range(len(sentences) - 1):

            s1 = sentences[i]

            s2 = sentences[i + 1]

            t1 = clean_text(s1)

            t2 = clean_text(s2)

            words1 = t1.split()

            words2 = t2.split()



            if not words1 or not words2:

                continue



            min_len = min(len(words1), len(words2))

            prefix_matches = 0

            for k in range(min_len):

                if words1[k] == words2[k]:

                    prefix_matches += 1

                else:

                    break



            is_false_start = False

            # Condition 1: 3+ words matched at prefix (e.g. "So today we will" vs "So today we will explore")

            if prefix_matches >= 3:

                is_false_start = True

            # Condition 2: short clause (<= 4 words) where 2+ words match

            elif len(words1) <= 4 and prefix_matches >= 2:

                is_false_start = True

            # Condition 3: s1 ended abruptly without period/question mark, followed by a pause and similar restart

            elif prefix_matches >= 2 and not s1[-1]["word"].rstrip().endswith((".", "?", "!")):

                is_false_start = True



            if is_false_start:

                word_ids = [w.get("id") for w in s1]

                repeated_takes.append({

                    "take_index": i,

                    "first_take": t1,

                    "second_take": t2,

                    "word_ids": word_ids

                })



        return repeated_takes



    def apply_ai_smart_draft(self) -> Dict[str, Any]:

        """

        AI First-Pass (Draft & Proofreading Mode):

        1. Cuts acoustic silences (>= 0.75s, preserving normal <= 0.7s word gaps).

        2. Detects repeated takes / stumbles and returns them as suggestions (never cut automatically).

        3. Updates subtitle cues according to kept speech.

        User retains full power to click any struck-out word or silence to restore it.

        """

        self.cut_silences(min_duration=0.75)


        # Retakes are SUGGESTIONS only: the creator accepts them one by one. Never set is_deleted here.
        repeated = self.detect_repeated_takes()
        self.repack_caption_cues()
        return {
            "repeated_takes": repeated,

            "silences_cut": sum(1 for s in self.silences if s.get("is_deleted")),

            "words_cut": sum(1 for w in self.words if w.get("is_deleted"))

        }





    def compute_cut_intervals(self, tail_padding_sec: Optional[float] = None) -> List[Dict[str, float]]:

        """

        Calculate merged cut intervals [start, end] in seconds.

        Four acoustic parameters shape the result (all live on the active pacing profile):

        - tail_padding_sec  : trailing room / phoneme decay preserved after each word

        - lead_in_sec       : breath attack preserved before the next word

        - sentence_gap_sec  : target air left between two kept sentences at a hard boundary

                              (Tight → 0 ms butt cut, Natural → 30 ms 1-frame pocket)

        - intra_clamp_sec   : target air between two kept words INSIDE a sentence when the

                              original pause is >= 0.75s (> 0.7s) and has no manually kept pause chip

        The last two were learnt directly from CapCut forensics on two reference reels

        Both default to 0 (= legacy behavior) when the profile is unset.

        """

        tail_buf = tail_padding_sec if tail_padding_sec is not None else getattr(self, "tail_padding_sec", 0.28)

        # lead_in: tight 15ms lead-in ensures breath inhalations/gasps right before speech are fully excised

        lead_in = getattr(self, "lead_in_sec", 0.015)

        if lead_in is None:

            lead_in = 0.015

        # Profile overrides apply only when the active pacing profile set them explicitly;

        # None (default) → keep legacy acoustic-protection-only behaviour.

        sg_raw = getattr(self, "sentence_gap_sec", None)

        ic_raw = getattr(self, "intra_sentence_clamp_sec", None)

        sentence_gap = max(0.0, float(sg_raw)) if sg_raw is not None else None

        intra_clamp = max(0.0, float(ic_raw)) if ic_raw is not None else None

        intra_trigger = max(intra_clamp or 0.0, 0.75)  # preserve normal <= 0.7s word gaps; only clamp pauses >= 0.75s

        dur = self.raw_duration
        if self.is_reordered():
            keeps = sorted(self.compute_keep_segments(tail_padding_sec=tail_padding_sec), key=lambda k: (k["start"], k["end"]))
            merged_keeps: List[Dict[str, float]] = []
            for k in keeps:
                if not merged_keeps:
                    merged_keeps.append(dict(k))
                elif k["start"] <= merged_keeps[-1]["end"] + 0.001:
                    merged_keeps[-1]["end"] = max(merged_keeps[-1]["end"], k["end"])
                else:
                    merged_keeps.append(dict(k))
            cuts: List[Dict[str, float]] = []
            cursor = 0.0
            for k in merged_keeps:
                if k["start"] > cursor + 0.001:
                    cuts.append({"start": round(cursor, 3), "end": round(k["start"], 3)})
                cursor = max(cursor, k["end"])
            if cursor < dur - 0.001:
                cuts.append({"start": round(cursor, 3), "end": round(dur, 3)})
            return cuts

        def get_lead_out(w: Dict[str, Any]) -> float:

            text = str(w.get("word", "")).strip().lower()

            # Whisper ASR timestamps consistently cut off unvoiced fricatives, sibilants, and plosives

            # (e.g. 'videos.', 'process', 'first', 'cut.') early by 120-220ms because unvoiced noise lacks pitch.

            # We strictly enforce generous tail lead-out so consonants NEVER get amputated!

            has_punct = any(text.endswith(p) for p in [".", "?", "!", ";", "...", "—", ","])

            clean_word = text.rstrip(".,?!;:—'\"")

            ends_sibilant = any(clean_word.endswith(s) for s in ["s", "sh", "ch", "x", "z", "th", "t", "d", "k", "p"])

            if has_punct or ends_sibilant:

                return max(0.24, min(tail_buf, 0.35))

            else:

                return max(0.15, min(tail_buf * 0.7, 0.25))



        def ends_sentence(w: Dict[str, Any]) -> bool:

            text = str(w.get("word", "")).strip()

            return any(text.endswith(p) for p in [".", "?", "!", "…"])



        raw_cuts = []

        kept_words = [w for w in self.words if not w.get("is_deleted")]

        db = self.get_envelope() if hasattr(self, "get_envelope") else None

        edges = {(e["after_word_id"], e["before_word_id"]): e for e in getattr(self, "cut_edges", [])}

        CONSONANT_FLOOR = 0.08  # INV-008: always keep this much after a kept word

        SNAP = 0.12



        if not kept_words:

            # Entire dialogue deleted -> cut whole duration

            raw_cuts.append({"start": 0.0, "end": dur})

        else:

            # 1. Start of video before first kept speech

            first_kept = kept_words[0]

            first_start = first_kept["start"]

            min_h_lead_in = 0.06  # minimum 60ms attack buffer

            has_start_cut = (any(w["start"] < first_start and w.get("is_deleted") for w in self.words) or
                            any(s["start"] < first_start and s.get("is_deleted") for s in self.silences))

            head_edge = edges.get((None, first_kept.get("id")))

            if head_edge:

                e_end = min(float(head_edge["cut_end"]), first_start - min_h_lead_in)

                if e_end > 0.02:

                    raw_cuts.append({"start": float(head_edge["cut_start"]), "end": round(e_end, 3), "manual": True})

            elif has_start_cut and (first_start - lead_in) > 0.04:

                h_end = first_start - max(min_h_lead_in, lead_in)

                deleted_before = [w for w in self.words if w.get("is_deleted") and w["end"] <= first_start + 1e-6]

                if deleted_before:

                    h_end = min(first_start - min_h_lead_in, max(h_end, max(w["end"] for w in deleted_before)))

                if db is not None:

                    h_end = quietest_point(db, h_end, SNAP, lo=h_end - 0.04, hi=first_start - min_h_lead_in)

                h_end = min(h_end, first_start - min_h_lead_in)

                if h_end > 0.02:

                    raw_cuts.append({"start": 0.0, "end": round(h_end, 3)})



            # 2. End of video after last kept speech

            last_kept = kept_words[-1]

            last_end = last_kept["end"]

            lo_last = get_lead_out(last_kept)

            has_end_cut = (any(w["end"] > last_end and w.get("is_deleted") for w in self.words) or
                          any(s["end"] > last_end and s.get("is_deleted") for s in self.silences))

            tail_edge = edges.get((last_kept.get("id"), None))

            if tail_edge:

                e_start = max(float(tail_edge["cut_start"]), last_end + CONSONANT_FLOOR)

                if float(tail_edge["cut_end"]) > e_start + 0.02:

                    raw_cuts.append({"start": round(e_start, 3), "end": float(tail_edge["cut_end"]), "manual": True})

            elif has_end_cut and (last_end + lo_last) < dur - 0.04:

                t_start = last_end + lo_last

                deleted_after = [w for w in self.words if w.get("is_deleted") and w["start"] >= last_end - 1e-6]

                cap = None

                if deleted_after:

                    t_start = max(t_start, last_end + CONSONANT_FLOOR)

                    # A struck word is removed whole: the tail cut never starts after it begins.

                    cap = max(min(w["start"] for w in deleted_after), last_end + CONSONANT_FLOOR)

                    t_start = min(t_start, cap)

                if db is not None:

                    hi = t_start + 0.04 if cap is None else min(t_start + 0.04, cap)

                    t_start = quietest_point(db, t_start, SNAP, lo=last_end + CONSONANT_FLOOR, hi=hi)

                t_start = max(t_start, last_end + CONSONANT_FLOOR)

                if t_start < dur - 0.02:

                    raw_cuts.append({"start": round(t_start, 3), "end": dur})



            # 3. Process gaps between consecutive kept words

            for i in range(len(kept_words) - 1):

                w_a = kept_words[i]

                w_b = kept_words[i + 1]

                gap_start = w_a["end"]

                gap_end = w_b["start"]

                raw_gap = gap_end - gap_start



                edge = edges.get((w_a.get("id"), w_b.get("id")))

                if edge:

                    # Sanitize: manual cut points must NEVER amputate neighbouring kept speech!

                    e_start = max(float(edge["cut_start"]), gap_start + CONSONANT_FLOOR)

                    e_end = min(float(edge["cut_end"]), gap_end - 0.06)

                    if e_end > e_start + 0.02:

                        raw_cuts.append({"start": round(e_start, 3), "end": round(e_end, 3), "manual": True})

                    continue



                deleted_between = [w for w in self.words if w_a["end"] <= w["start"] and w["end"] <= w_b["start"] and w.get("is_deleted")]

                silences_between = [s for s in self.silences if s["start"] >= gap_start - 0.15 and s["end"] <= gap_end + 0.15 and s.get("is_deleted")]

                kept_silences_between = [

                    s for s in self.silences

                    if not s.get("is_deleted")

                    and s["start"] >= gap_start - 0.15

                    and s["end"] <= gap_end + 0.15

                    and gap_start < 0.5 * (float(s["start"]) + float(s["end"])) < gap_end

                ]

                sentence_boundary = ends_sentence(w_a)

                # Intra-sentence air clamp (learnt CapCut rule): preserve normal

                # <= 0.7s word gaps and any pause chip explicitly kept by the user;

                # only clamp un-chipped prolonged pauses >= 0.75s to intra_clamp_sec.

                needs_intra_clamp = (

                    intra_clamp is not None

                    and intra_clamp >= 0.0

                    and not sentence_boundary

                    and not deleted_between

                    and not silences_between

                    and not kept_silences_between

                    and round(raw_gap, 3) >= intra_trigger

                )



                if deleted_between or silences_between or needs_intra_clamp:

                    lo = get_lead_out(w_a)

                    # Cut strictly starts after the lead-out tail of w_a (preserves full consonant decay!)

                    c_start = gap_start + lo

                    # Cut strictly extends up to lead_in before w_b (chops off preceding inhalation breath/gasp!)

                    min_lead_in = 0.06  # 60ms protected pre-speech attack buffer

                    effective_lead_in = max(min_lead_in, lead_in)

                    c_end = gap_end - effective_lead_in

                    if deleted_between:

                        del_s = min(w["start"] for w in deleted_between)

                        del_e = max(w["end"] for w in deleted_between)

                        c_start = min(c_start, max(del_s, gap_start + CONSONANT_FLOOR))

                        c_end = min(gap_end - min_lead_in, max(c_end, del_e))

                    if db is not None:

                        c_start = quietest_point(db, c_start, SNAP, lo=gap_start + CONSONANT_FLOOR, hi=c_start + 0.04)

                        c_end = quietest_point(db, c_end, SNAP, lo=c_end - 0.04, hi=gap_end - min_lead_in)



                    min_delta = 0.02

                    if sentence_boundary and sentence_gap is not None and (deleted_between or silences_between):

                        # Shape exact air between sentences without ever invading w_a's lead-out

                        avail = max(0.0, c_end - c_start)

                        if avail > sentence_gap:

                            c_end = round(c_end - sentence_gap, 3)

                    elif needs_intra_clamp:

                        avail = max(0.0, c_end - c_start)

                        if avail > intra_clamp:

                            c_end = round(c_end - intra_clamp, 3)



                    # Strict invariant clamp: cut must NEVER touch w_a or w_b

                    c_start = max(c_start, gap_start + CONSONANT_FLOOR)

                    c_end = min(c_end, gap_end - min_lead_in)
                    c_start, c_end = self._struck_word_cut(c_start, c_end, deleted_between, gap_start, gap_end, db)



                    if c_end > c_start + min_delta:

                        raw_cuts.append({"start": round(c_start, 3), "end": round(c_end, 3)})

                    elif deleted_between:

                        del_s = min(w["start"] for w in deleted_between)

                        del_e = min(gap_end - min_lead_in, max(w["end"] for w in deleted_between))

                        safe_s = max(c_start, del_s)

                        if del_e > safe_s + min_delta:

                            raw_cuts.append({"start": round(safe_s, 3), "end": round(del_e, 3)})



        # 4. Process any standalone deleted silences not bounding kept words

        for s in self.silences:

            if s.get("is_deleted"):

                s_start = float(s["start"])

                s_end = float(s["end"])

                # If silence already inside an existing cut, skip

                prev_kept = [w for w in kept_words if w["end"] <= s_start + 0.05]

                next_kept = [w for w in kept_words if w["start"] >= s_end - 0.05]

                w_p = prev_kept[-1] if prev_kept else None

                w_n = next_kept[0] if next_kept else None

                if (w_p.get("id") if w_p else None, w_n.get("id") if w_n else None) in edges:

                    continue  # the user set this join by hand in Transcript Zoom

                min_s_lead = 0.06  # 60ms protected pre-speech attack buffer

                adj_start = max(s_start, (w_p["end"] + get_lead_out(w_p)) if w_p else s_start)

                adj_end = min(s_end, (w_n["start"] - max(min_s_lead, lead_in)) if w_n else s_end)

                if db is not None and adj_end > adj_start + 0.05:

                    adj_start = quietest_point(db, adj_start, SNAP, lo=(w_p["end"] + CONSONANT_FLOOR) if w_p else s_start, hi=adj_start + 0.04)

                    adj_end = quietest_point(db, adj_end, SNAP, lo=adj_end - 0.04, hi=(w_n["start"] - min_s_lead) if w_n else s_end)

                if w_p:

                    adj_start = max(adj_start, w_p["end"] + CONSONANT_FLOOR)

                if w_n:

                    adj_end = min(adj_end, w_n["start"] - min_s_lead)

                if adj_end > adj_start + 0.03:

                    raw_cuts.append({"start": round(adj_start, 3), "end": round(adj_end, 3)})



        raw_cuts = [{"start": max(0., c["start"]), "end": min(dur, c["end"])} for c in raw_cuts]

        raw_cuts = [c for c in raw_cuts if c["end"] > c["start"]]

        raw_cuts.sort(key=lambda x: x["start"])



        # Merge overlapping or touching cuts (within 40ms)

        merged = []

        for c in raw_cuts:

            if not merged:

                merged.append(dict(c))

            else:

                last = merged[-1]

                if c["start"] <= last["end"] + 0.04:

                    last["end"] = max(last["end"], c["end"])

                else:

                    merged.append(dict(c))

        return merged



    def _compute_reordered_keep_segments(self, tail_padding_sec: Optional[float] = None) -> List[Dict[str, float]]:
        """Calculate ordered kept segments per contiguous source block with strict seam bounding."""
        tail_buf = tail_padding_sec if tail_padding_sec is not None else getattr(self, "tail_padding_sec", 0.28)
        lead_in = getattr(self, "lead_in_sec", 0.015)
        if lead_in is None:
            lead_in = 0.015
        sg_raw = getattr(self, "sentence_gap_sec", None)
        ic_raw = getattr(self, "intra_sentence_clamp_sec", None)
        sentence_gap = max(0.0, float(sg_raw)) if sg_raw is not None else None
        intra_clamp = max(0.0, float(ic_raw)) if ic_raw is not None else None
        intra_trigger = max(intra_clamp or 0.0, 0.75)
        dur = float(self.raw_duration)

        def get_lead_out(w: Dict[str, Any]) -> float:
            text = str(w.get("word", "")).strip().lower()
            has_punct = any(text.endswith(p) for p in [".", "?", "!", ";", "...", "—", ","])
            clean_word = text.rstrip(".,?!;:—'\"")
            ends_sibilant = any(clean_word.endswith(s) for s in ["s", "sh", "ch", "x", "z", "th", "t", "d", "k", "p"])
            if has_punct or ends_sibilant:
                return max(0.24, min(tail_buf, 0.35))
            return max(0.15, min(tail_buf * 0.7, 0.25))

        def ends_sentence(w: Dict[str, Any]) -> bool:
            text = str(w.get("word", "")).strip()
            return any(text.endswith(p) for p in [".", "?", "!", "…"])

        db = self.get_envelope() if hasattr(self, "get_envelope") else None
        edges = {(e["after_word_id"], e["before_word_id"]): e for e in getattr(self, "cut_edges", [])}
        CONSONANT_FLOOR = 0.08
        SNAP = 0.12
        min_lead_in = 0.06

        blocks = self.get_timeline_blocks()
        ordered_keeps: List[Dict[str, float]] = []

        for blk in blocks:
            blk_words = blk["words"]
            kept_b = [w for w in blk_words if not w.get("is_deleted")]
            if not kept_b:
                continue

            prev_src = blk["prev_src_word"]
            next_src = blk["next_src_word"]
            dom_lo = float(prev_src["end"]) if prev_src is not None else 0.0
            dom_hi = float(next_src["start"]) if next_src is not None else dur
            dom_lo = max(0.0, min(dom_lo, dur))
            dom_hi = max(dom_lo, min(dom_hi, dur))

            first_kept = kept_b[0]
            last_kept = kept_b[-1]
            first_start = float(first_kept["start"])
            last_end = float(last_kept["end"])

            # 1. Block head boundary (never crosses into prev_src)
            is_reel_head = (blk["block_index"] == 0 and prev_src is None)
            head_edge = edges.get((None, first_kept.get("id"))) if is_reel_head else None
            if is_reel_head:
                has_start_cut = (
                    any(w["start"] < first_start and w.get("is_deleted") for w in blk_words)
                    or any(s["start"] < first_start and s.get("is_deleted") for s in self.silences)
                )
                if head_edge:
                    e_end = min(float(head_edge["cut_end"]), first_start - min_lead_in)
                    block_start = round(e_end, 3) if e_end > 0.02 else 0.0
                elif has_start_cut and (first_start - lead_in) > 0.04:
                    h_end = first_start - max(min_lead_in, lead_in)
                    deleted_before = [w for w in blk_words if w.get("is_deleted") and w["end"] <= first_start + 1e-6]
                    if deleted_before:
                        h_end = min(first_start - min_lead_in, max(h_end, max(w["end"] for w in deleted_before)))
                    if db is not None:
                        h_end = quietest_point(db, h_end, SNAP, lo=max(0.0, h_end - 0.04), hi=first_start - min_lead_in)
                    h_end = min(h_end, first_start - min_lead_in)
                    block_start = max(dom_lo, round(h_end, 3)) if h_end > 0.02 else dom_lo
                else:
                    block_start = dom_lo
            else:
                avail_head = max(0.0, first_start - dom_lo)
                safe_lead = min(max(min_lead_in, lead_in), avail_head)
                h_end = first_start - safe_lead
                deleted_before = [w for w in blk_words if w.get("is_deleted") and w["end"] <= first_start + 1e-6]
                if deleted_before:
                    h_end = max(h_end, max(float(w["end"]) for w in deleted_before))
                max_safe_start = first_start - min(min_lead_in, avail_head)
                h_end = max(dom_lo, min(max_safe_start, h_end))
                if db is not None:
                    q_lo = max(dom_lo, h_end - 0.04)
                    q_hi = max_safe_start
                    if q_hi > q_lo:
                        h_end = quietest_point(db, h_end, SNAP, lo=q_lo, hi=q_hi)
                block_start = max(dom_lo, min(first_start, round(h_end, 3)))

            # 2. Block tail boundary (never crosses into next_src)
            is_reel_tail = (blk["block_index"] == len(blocks) - 1 and next_src is None)
            lo_last = get_lead_out(last_kept)
            tail_edge = edges.get((last_kept.get("id"), None)) if is_reel_tail else None
            avail_tail = max(0.0, dom_hi - last_end)
            min_safe_end = min(dom_hi, last_end + min(CONSONANT_FLOOR, avail_tail))
            if is_reel_tail:
                has_end_cut = (
                    any(w["end"] > last_end and w.get("is_deleted") for w in blk_words)
                    or any(s["end"] > last_end and s.get("is_deleted") for s in self.silences)
                )
                if tail_edge:
                    e_start = max(float(tail_edge["cut_start"]), last_end + CONSONANT_FLOOR)
                    block_end = round(e_start, 3) if float(tail_edge["cut_end"]) > e_start + 0.02 else dur
                elif has_end_cut and (last_end + lo_last) < dur - 0.04:
                    t_start = last_end + lo_last
                    if db is not None:
                        t_start = quietest_point(db, t_start, SNAP, lo=last_end + CONSONANT_FLOOR, hi=t_start + 0.04)
                    t_start = max(t_start, last_end + CONSONANT_FLOOR)
                    block_end = min(dom_hi, round(t_start, 3)) if t_start < dur - 0.02 else dom_hi
                else:
                    block_end = dom_hi
            else:
                t_start = last_end + lo_last
                deleted_after = [w for w in blk_words if w.get("is_deleted") and w["start"] >= last_end - 1e-6]
                if deleted_after:
                    del_s = min(float(w["start"]) for w in deleted_after)
                    t_start = min(t_start, max(del_s, min_safe_end))
                t_start = max(min_safe_end, min(dom_hi, t_start))
                if db is not None:
                    q_lo = min_safe_end
                    q_hi = min(dom_hi, t_start + 0.04)
                    if q_hi > q_lo:
                        t_start = quietest_point(db, t_start, SNAP, lo=q_lo, hi=q_hi)
                block_end = max(min_safe_end, min(dom_hi, round(t_start, 3)))

            if block_end <= block_start + 0.005:
                continue

            # 3. Intra-block cuts between consecutive kept words in blk
            raw_cuts: List[Dict[str, float]] = []
            for i in range(len(kept_b) - 1):
                w_a = kept_b[i]
                w_b = kept_b[i + 1]
                gap_start = float(w_a["end"])
                gap_end = float(w_b["start"])
                raw_gap = gap_end - gap_start

                edge = edges.get((w_a.get("id"), w_b.get("id")))
                if edge:
                    e_start = max(float(edge["cut_start"]), gap_start + CONSONANT_FLOOR)
                    e_end = min(float(edge["cut_end"]), gap_end - min_lead_in)
                    if e_end > e_start + 0.02:
                        raw_cuts.append({"start": round(e_start, 3), "end": round(e_end, 3)})
                    continue

                deleted_between = [w for w in blk_words if w_a["end"] <= w["start"] and w["end"] <= w_b["start"] and w.get("is_deleted")]
                silences_between = [s for s in self.silences if s["start"] >= gap_start - 0.15 and s["end"] <= gap_end + 0.15 and s.get("is_deleted")]
                kept_silences_between = [
                    s for s in self.silences
                    if not s.get("is_deleted")
                    and s["start"] >= gap_start - 0.15
                    and s["end"] <= gap_end + 0.15
                    and gap_start < 0.5 * (float(s["start"]) + float(s["end"])) < gap_end
                ]
                sentence_boundary = ends_sentence(w_a)
                needs_intra_clamp = (
                    intra_clamp is not None
                    and intra_clamp >= 0.0
                    and not sentence_boundary
                    and not deleted_between
                    and not silences_between
                    and not kept_silences_between
                    and round(raw_gap, 3) >= intra_trigger
                )
                if deleted_between or silences_between or needs_intra_clamp:
                    lo = get_lead_out(w_a)
                    c_start = gap_start + lo
                    effective_lead_in = max(min_lead_in, lead_in)
                    c_end = gap_end - effective_lead_in
                    if deleted_between:
                        del_s = min(w["start"] for w in deleted_between)
                        del_e = max(w["end"] for w in deleted_between)
                        c_start = min(c_start, max(del_s, gap_start + CONSONANT_FLOOR))
                        c_end = min(gap_end - min_lead_in, max(c_end, del_e))
                    if db is not None:
                        c_start = quietest_point(db, c_start, SNAP, lo=gap_start + CONSONANT_FLOOR, hi=c_start + 0.04)
                        c_end = quietest_point(db, c_end, SNAP, lo=c_end - 0.04, hi=gap_end - min_lead_in)

                    min_delta = 0.02
                    if sentence_boundary and sentence_gap is not None and (deleted_between or silences_between):
                        avail = max(0.0, c_end - c_start)
                        if avail > sentence_gap:
                            c_end = round(c_end - sentence_gap, 3)
                    elif needs_intra_clamp:
                        avail = max(0.0, c_end - c_start)
                        if avail > intra_clamp:
                            c_end = round(c_end - intra_clamp, 3)

                    c_start = max(c_start, gap_start + CONSONANT_FLOOR)
                    c_end = min(c_end, gap_end - min_lead_in)
                    c_start, c_end = self._struck_word_cut(c_start, c_end, deleted_between, gap_start, gap_end, db)
                    if c_end > c_start + min_delta:
                        raw_cuts.append({"start": round(c_start, 3), "end": round(c_end, 3)})
                    elif deleted_between:
                        del_s = min(w["start"] for w in deleted_between)
                        del_e = min(gap_end - min_lead_in, max(w["end"] for w in deleted_between))
                        safe_s = max(c_start, del_s)
                        if del_e > safe_s + min_delta:
                            raw_cuts.append({"start": round(safe_s, 3), "end": round(del_e, 3)})

            # 4. Standalone deleted silences bounded within [block_start, block_end]
            for s in self.silences:
                if not s.get("is_deleted"):
                    continue
                s_start = float(s["start"])
                s_end = float(s["end"])
                if s_end <= block_start + 0.02 or s_start >= block_end - 0.02:
                    continue
                prev_kept = [w for w in kept_b if w["end"] <= s_start + 0.05]
                next_kept = [w for w in kept_b if w["start"] >= s_end - 0.05]
                w_p = prev_kept[-1] if prev_kept else None
                w_n = next_kept[0] if next_kept else None
                if (w_p.get("id") if w_p else None, w_n.get("id") if w_n else None) in edges:
                    continue
                adj_start = max(block_start, s_start, (w_p["end"] + get_lead_out(w_p)) if w_p else block_start)
                adj_end = min(block_end, s_end, (w_n["start"] - max(min_lead_in, lead_in)) if w_n else block_end)
                if db is not None and adj_end > adj_start + 0.05:
                    adj_start = quietest_point(
                        db, adj_start, SNAP,
                        lo=max(block_start, (w_p["end"] + CONSONANT_FLOOR) if w_p else block_start),
                        hi=adj_start + 0.04,
                    )
                    adj_end = quietest_point(
                        db, adj_end, SNAP,
                        lo=adj_end - 0.04,
                        hi=min(block_end, (w_n["start"] - min_lead_in) if w_n else block_end),
                    )
                if w_p:
                    adj_start = max(adj_start, w_p["end"] + CONSONANT_FLOOR)
                if w_n:
                    adj_end = min(adj_end, w_n["start"] - min_lead_in)
                adj_start = max(block_start, adj_start)
                adj_end = min(block_end, adj_end)
                if adj_end > adj_start + 0.03:
                    raw_cuts.append({"start": round(adj_start, 3), "end": round(adj_end, 3)})

            # Clamp, sort & merge block_cuts, then emit complement segments in block order
            raw_cuts = [{"start": max(block_start, c["start"]), "end": min(block_end, c["end"])} for c in raw_cuts]
            raw_cuts = [c for c in raw_cuts if c["end"] > c["start"]]
            raw_cuts.sort(key=lambda x: x["start"])
            merged: List[Dict[str, float]] = []
            for c in raw_cuts:
                if not merged:
                    merged.append(dict(c))
                else:
                    last = merged[-1]
                    if c["start"] <= last["end"] + 0.04:
                        last["end"] = max(last["end"], c["end"])
                    else:
                        merged.append(dict(c))

            cursor = block_start
            for c in merged:
                if c["start"] > cursor:
                    ordered_keeps.append({"start": round(cursor, 3), "end": round(c["start"], 3)})
                cursor = max(cursor, c["end"])
            if cursor < block_end:
                ordered_keeps.append({"start": round(cursor, 3), "end": round(block_end, 3)})

        return ordered_keeps

    def compute_keep_segments(self, tail_padding_sec: Optional[float] = None) -> List[Dict[str, float]]:
        """Calculate ordered kept video intervals [(start, end)] in timeline playback order."""
        if self.is_reordered():
            return self._compute_reordered_keep_segments(tail_padding_sec=tail_padding_sec)
        cuts = self.compute_cut_intervals(tail_padding_sec=tail_padding_sec)
        keeps = []
        cursor = 0.0
        dur = self.raw_duration
        for c in cuts:
            if c["start"] > cursor:
                keeps.append({"start": cursor, "end": c["start"]})
            cursor = max(cursor, c["end"])
        if cursor < dur:
            keeps.append({"start": cursor, "end": dur})
        return keeps



    def get_summary(self) -> Dict[str, Any]:

        """Get live summary metrics for the editor UI."""

        keeps = self.compute_keep_segments()

        edited_duration = sum(k["end"] - k["start"] for k in keeps)

        cut_duration = max(0.0, self.raw_duration - edited_duration)

        deleted_words_count = sum(1 for w in self.words if w.get("is_deleted"))

        deleted_silences_count = sum(1 for s in self.silences if s.get("is_deleted"))



        return {

            "project_name": self.project_name,

            "raw_duration": round(self.raw_duration, 2),

            "edited_duration": round(edited_duration, 2),

            "cut_duration": round(cut_duration, 2),

            "total_words": len(self.words),

            "deleted_words": deleted_words_count,

            "total_silences": len(self.silences),

            "deleted_silences": deleted_silences_count,

            "clips_count": len(keeps)

        }



    def to_drift_json(self, exported_video_path: Optional[str] = None) -> Dict[str, Any]:

        """

        Export to official CutWire Drift v14 Project JSON schema.

        Reads seamlessly in Drift.exe.

        If exported_video_path is given, uses the rendered First Cut video as the primary timeline asset.

        """

        if self.read_only:

            return copy.deepcopy(self._source_document)

        keeps = self.compute_keep_segments()



        def timeline_time(source_time):
            return map_source_to_timeline(source_time, keeps)



        is_exported = bool(exported_video_path and os.path.exists(exported_video_path))

        target_asset_id = "asset_first_cut" if is_exported else self.asset_id



        # Build Main Video Track clips

        video_clips = []

        timeline_cursor_us = 0

        for idx, k in enumerate(keeps):

            clip_id = f"clip_{idx+1}_{str(uuid.uuid4())[:6]}"

            clip_dur_us = int((k["end"] - k["start"]) * 1_000_000)



            if is_exported:

                # Slices of the exported First Cut video matching each scene

                src_in_us = timeline_cursor_us

                src_out_us = timeline_cursor_us + clip_dur_us

            else:

                # Slices of the raw video

                src_in_us = int(k["start"] * 1_000_000)

                src_out_us = int(k["end"] * 1_000_000)



            video_clips.append({

                "id": clip_id,

                "assetId": target_asset_id,

                "name": f"Scene {idx+1}",

                "type": "Video",

                "timelineStartUs": float(timeline_cursor_us),

                "timelineDurationUs": float(clip_dur_us),

                "srcInUs": float(src_in_us),

                "srcOutUs": float(src_out_us),

                "speed": 1.0,

                "speedCurve": [],

                "reverse": False,

                "flipH": False,

                "flipV": False,

                "fadeInUs": 0.0,

                "fadeOutUs": 0.0,

                "fadeCurve": "linear",

                "subtitleCues": []

            })

            timeline_cursor_us += clip_dur_us



        # Build Subtitle Track cues mapped to timeline time

        sub_cues = []

        for cue in self.caption_cues:

            c_start = cue["start"]

            c_end = cue["end"]

            tl_start = timeline_time(c_start)

            tl_end = timeline_time(c_end)



            if tl_start is not None and tl_end is not None and tl_end > tl_start:

                sub_cues.append({

                    "startUs": float(int(tl_start * 1_000_000)),

                    "endUs": float(int(tl_end * 1_000_000)),

                    "text": cue["text"]

                })



        subtitle_clips = []

        if sub_cues:

            subtitle_clips.append({

                "id": "sub_track_clip_1",

                "name": f"Captions ({len(sub_cues)})",

                "type": "Subtitle",

                "timelineStartUs": 0.0,

                "timelineDurationUs": float(timeline_cursor_us),

                "srcInUs": 0.0,

                "srcOutUs": float(timeline_cursor_us),

                "speed": 1.0,

                "textStyle": build_drift_text_style(self.caption_style),

                "subtitleCues": sub_cues

            })



        # Build Transcript representation for the asset

        drift_transcript_words = []
        source_iter = self.ordered_words() if is_exported else self._source_ordered_words()
        for w in source_iter:
            if is_exported:

                if not w.get("is_deleted", False):

                    tl_start = timeline_time(w["start"])

                    tl_end = timeline_time(w["end"])

                    if tl_end > tl_start:

                        drift_transcript_words.append({

                            "startUs": int(tl_start * 1_000_000),

                            "endUs": int(tl_end * 1_000_000),

                            "text": w["word"],

                            "confidence": float(w.get("confidence", 0.95)),

                            "type": 0

                        })

            else:

                drift_transcript_words.append({

                    "startUs": int(w["start"] * 1_000_000),

                    "endUs": int(w["end"] * 1_000_000),

                    "text": w["word"],

                    "confidence": float(w.get("confidence", 0.95)),

                    "type": 0

                })



        if is_exported:

            exp_p = Path(exported_video_path).resolve()

            total_dur = sum(k["end"] - k["start"] for k in keeps)

            total_dur_us = float(int(total_dur * 1_000_000))

            asset_obj = {

                "id": target_asset_id,

                "name": exp_p.name,

                "kind": "video",

                "durationUs": total_dur_us,

                "duration": f"{total_dur:.2f}s",

                "path": str(exp_p),

                "width": self.orig_width,

                "height": self.orig_height,

                "fps": self.fps,

                "rotationDegrees": 0,

                "rotationOverride": 0,

                "trimInUs": 0.0,

                "trimOutUs": total_dur_us,

                "sampleRate": 48000,

                "channels": 2,

                "codecName": "h264",

                "hasAudio": True,

                "transcript": {

                    "engine": "whisper",

                    "language": "en",

                    "createdAt": self.created_at,

                    "words": drift_transcript_words

                }

            }

            project_assets = [asset_obj]

            if os.path.exists(self.video_path):

                project_assets.append({

                    "id": self.asset_id,

                    "name": "Raw Footage (Original)",

                    "kind": "video",

                    "durationUs": float(self.asset_duration_us),

                    "duration": f"{self.raw_duration:.2f}s",

                    "path": self.video_path,

                    "width": self.orig_width,

                    "height": self.orig_height,

                    "fps": self.fps,

                    "rotationDegrees": 0,

                    "rotationOverride": 0,

                    "trimInUs": 0.0,

                    "trimOutUs": float(self.asset_duration_us),

                    "sampleRate": 48000,

                    "channels": 2,

                    "codecName": "h264",

                    "hasAudio": True

                })

        else:

            asset_obj = {

                "id": self.asset_id,

                "name": os.path.basename(self.video_path),

                "kind": "video",

                "durationUs": float(self.asset_duration_us),

                "duration": f"{self.raw_duration:.2f}s",

                "path": self.video_path,

                "width": self.orig_width,

                "height": self.orig_height,

                "fps": self.fps,

                "rotationDegrees": 0,

                "rotationOverride": 0,

                "trimInUs": 0.0,

                "trimOutUs": float(self.asset_duration_us),

                "sampleRate": 48000,

                "channels": 2,

                "codecName": "h264",

                "hasAudio": True,

                "transcript": {

                    "engine": "whisper",

                    "language": "en",

                    "createdAt": self.created_at,

                    "words": drift_transcript_words

                }

            }

            project_assets = [asset_obj]



        tracks = [

            {

                "id": "track_video_main",

                "type": "Video",

                "name": "Main Video",

                "muted": False,

                "hidden": False,

                "locked": False,

                "solo": False,

                "volume": 1.0,

                "pan": 0.0,

                "clips": video_clips,

                "transitions": []

            }

        ]



        if subtitle_clips:

            tracks.append({

                "id": "track_subtitles",

                "type": "Subtitle",

                "name": "Captions",

                "muted": False,

                "hidden": False,

                "locked": False,

                "solo": False,

                "volume": 1.0,

                "pan": 0.0,

                "clips": subtitle_clips,

                "transitions": []

            })



        if self.other_tracks:

            tracks.extend(self.other_tracks)



        document = {

            "version": 11,

            "projectName": self.project_name,

            "id": self.project_id,

            "author": "Video Drift AI Studio",

            "description": "Edited with Video Drift AI Studio (Word & SRT First Layer)",

            "createdAt": self.created_at,

            "modifiedAt": datetime.now(timezone.utc).isoformat(),

            "fps": self.fps,

            "width": self.width,

            "height": self.height,

            "sampleRate": 48000,

            "assets": project_assets,

            "binFolders": [],

            "tracks": tracks,

            "bookmarks": [],

            "background": {

                "kind": "solid",

                "color": "#ff000000",

                "blurStrength": 0.0

            }

        }

        if self._source_document and not is_exported:

            original = copy.deepcopy(self._source_document)

            source_assets = {a['id']: a for a in original.get('assets', [])}

            asset = source_assets.get(self.asset_id, {})

            asset.update(asset_obj)

            document['assets'] = [asset] + [a for a in source_assets.values() if a['id'] != self.asset_id]

            original.update(document)

            document = original

        document['aiStudio'] = {

            'version': 1, 'words': copy.deepcopy(self.words),

            'silences': copy.deepcopy(self.silences),

            'captionCues': copy.deepcopy(self.caption_cues), 'captionStyle': self.caption_style,

            'captionPosY': getattr(self, 'caption_position_y', 0.82),

            'captionPosX': getattr(self, 'caption_position_x', 0.50),

            'captionCustomStyles': copy.deepcopy(getattr(self, 'caption_custom_styles', {})),
            'captionEmphasisGroups': copy.deepcopy(getattr(self, 'caption_emphasis_groups', [])),

            'tailPaddingSec': getattr(self, 'tail_padding_sec', 0.28),

            'leadInSec': getattr(self, 'lead_in_sec', 0.015),

            'sentenceGapSec': getattr(self, 'sentence_gap_sec', None),

            'intraSentenceClampSec': getattr(self, 'intra_sentence_clamp_sec', None),

            'activePacingProfile': getattr(self, 'active_pacing_profile', None),

            'timelineOrder': copy.deepcopy(getattr(self, 'timeline_order', [])),
            'cutEdges': copy.deepcopy(getattr(self, 'cut_edges', [])),
            'audioEnhanced': getattr(self, 'audio_enhanced', False),
            'companionVideo': {
                'path': getattr(self, 'companion_video_path', None),
                'syncOffsetSec': float(getattr(self, 'companion_sync_offset_sec', 0.0) or 0.0),
                'muteAudio': bool(getattr(self, 'companion_mute_audio', True)),
                'fpsMode': str(getattr(self, 'companion_fps_mode', 'match_camera') or 'match_camera'),
            } if getattr(self, 'companion_video_path', None) else None,
            'timelineParts': copy.deepcopy(getattr(self, 'timeline_parts', [])),
            'brollClips': copy.deepcopy(getattr(self, 'broll_clips', [])),
            'storyPlan': copy.deepcopy(getattr(self, 'story_plan', None)),
            'inputProjectDir': getattr(self, 'input_project_dir', None),
            'sources': copy.deepcopy(getattr(self, 'sources', None)),
            'clip_offsets': copy.deepcopy(getattr(self, 'clip_offsets', None)),
            'proxy_path': getattr(self, 'proxy_path', None),

            'timelineHash': self._timeline_hash(document),

        }

        return document



    @staticmethod

    def _timeline_hash(document):

        fields = {k: v for k, v in document.items() if k not in {'aiStudio', 'modifiedAt'}}

        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()



    def check_writable(self):

        if self.read_only:

            raise ValueError('This project contains desktop edits. Continue editing it in Drift; upload the original video for a new rough cut.')

        if self._saved_path and self._saved_hash:

            path = Path(self._saved_path)

            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != self._saved_hash:

                raise ValueError('The project changed on disk. Reopen it before making further edits.')



    def save_to_drift_file(self, target_filepath: str, allow_overwrite: bool = False, exported_video_path: Optional[str] = None):

        """Serialize and write project directly to a .drift file."""

        os.makedirs(os.path.dirname(os.path.abspath(target_filepath)), exist_ok=True)

        self.check_writable()

        target = Path(target_filepath).resolve()

        if target.exists() and str(target) != self._saved_path and not allow_overwrite:

            raise ValueError('Refusing to overwrite an existing project. Choose a new filename.')

        payload = json.dumps(self.to_drift_json(exported_video_path=exported_video_path), indent=2).encode('utf-8')

        temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.tmp')

        try:

            with temporary.open('xb') as f:

                f.write(payload)

                f.flush()

                os.fsync(f.fileno())

            self.check_writable()

            if target.exists():

                backup = target.with_name(target.name + '.bak')

                backup.write_bytes(target.read_bytes())

            os.replace(temporary, target)

        finally:

            temporary.unlink(missing_ok=True)

        self._saved_path = str(target)

        self._saved_hash = hashlib.sha256(payload).hexdigest()

        return target_filepath



    def export_srt_content(self) -> str:

        """Export timeline-aligned subtitle cues as standard SRT format."""

        keeps = self.compute_keep_segments()

        lines = []

        cue_idx = 1

        for cue in self.caption_cues:
            def timeline_time(source_time):
                return map_source_to_timeline(source_time, keeps)

            tl_start = timeline_time(cue["start"])

            tl_end = timeline_time(cue["end"])

            if tl_end > tl_start + 0.05:

                def format_srt_time(sec):

                    # Round to the nearest millisecond FIRST so values like 59.9999

                    # cannot leak ms=1000 into the formatted field.

                    total_ms = int(round(max(0.0, sec) * 1000))

                    h, rem_ms = divmod(total_ms, 3_600_000)

                    m, rem_ms = divmod(rem_ms, 60_000)

                    s, ms = divmod(rem_ms, 1000)

                    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

                lines.append(f"{cue_idx}")

                lines.append(f"{format_srt_time(tl_start)} --> {format_srt_time(tl_end)}")

                cue_text = cue["text"]
                _pre = CAPTION_PRESETS.get(self.caption_style, {})
                if _pre.get("stream_case") == "natural" and _pre.get("uppercase") and not cue.get("emphasis"):
                    cue_text = cue_text.upper()  # natural-case stream: normal captions export in the preset's case
                clean_lines = [l.strip() for l in cue_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]

                lines.append("\n".join(l for l in clean_lines if l))

                lines.append("")

                cue_idx += 1

        return "\n".join(lines)



    # ------------------------------------------------------------------ load-time normalisation
    # Shared by every project reader, so a project opens the same whatever file it came from.
    def _sanitize_cut_edges(self, edges) -> List[Dict[str, Any]]:
        """Clamp saved cut edges so no edge amputates neighbouring kept words; drop the ones left empty."""
        clean_edges = []
        by_id = {w['id']: w for w in self.words}
        for e in edges or []:
            a_id, b_id = e.get('after_word_id'), e.get('before_word_id')
            c_s, c_e = float(e.get('cut_start', 0.0)), float(e.get('cut_end', 0.0))
            lo = by_id[a_id]['end'] if a_id in by_id else 0.0
            hi = by_id[b_id]['start'] if b_id in by_id else float(self.raw_duration)
            c_s = max(c_s, lo)
            c_e = min(c_e, hi)
            if c_e > c_s + 0.02:
                e['cut_start'] = round(c_s, 3)
                e['cut_end'] = round(c_e, 3)
                clean_edges.append(e)
        return clean_edges

    def _reconcile_loaded_duration(self) -> None:
        """Auto-reconcile raw_duration and asset duration across multi-part timelines; fill missing part_index."""
        max_part_end = max((float(pt.get("raw_end", 0.0) or 0.0) for pt in self.timeline_parts), default=0.0)
        max_word_end = max((float(w.get("end", 0.0) or 0.0) for w in self.words), default=0.0)
        media_file_dur = 0.0
        if self.video_path and Path(self.video_path).is_file():
            try:
                from scriptcut.engine.companion_sync import probe_media_specs
                media_file_dur = float(probe_media_specs(self.video_path).get("duration", 0.0) or 0.0)
            except Exception:
                pass
        reconciled_dur = max(self.raw_duration, max_part_end, max_word_end, media_file_dur)
        if reconciled_dur > self.raw_duration:
            self.raw_duration = reconciled_dur
            self.asset_duration_us = int(reconciled_dur * 1_000_000)

        # Reconcile part_index on words from clip_index if missing
        if self.timeline_parts:
            for w in self.words:
                if w.get("part_index") is None or w.get("part_index") == -1:
                    c_idx = w.get("clip_index")
                    if c_idx is not None and 0 <= c_idx < len(self.timeline_parts):
                        w["part_index"] = c_idx

    def _settle_loaded_pauses(self) -> None:
        """Auto-harmonization: If project words have swallowed pauses (words >= 1.0s) and media exists,
        automatically harmonize with acoustic silences so creator sees all real pauses immediately."""
        has_bloated_words = any((w.get("end", 0) - w.get("start", 0)) >= 0.85 for w in self.words) or len(self.silences) == 0
        if has_bloated_words and Path(self.video_path).is_file():
            try:
                self.harmonize_project_pauses()
            except Exception as exc:
                logger.warning("Auto-harmonization on project load failed: %s", exc)
                self.ensure_speech_gap_silences(min_gap=0.15)
        else:
            self.ensure_speech_gap_silences(min_gap=0.15)

    @classmethod

    def load_from_drift_file(cls, drift_path: str) -> "DriftProjectModel":

        """

        Rehydrate project model directly from an existing .drift project file.

        Supports both plain JSON and compressed DRIFTPRJ binary bundles.

        Studio files restore editing state; native desktop edits are read-only.

        """

        data = {}

        with open(drift_path, "rb") as f:

            header = f.read(8)

            if header.startswith(b"DRIFTPRJ"):

                import struct, zstandard

                container_ver, stored_size, raw_size = struct.unpack("<III", f.read(12))

                sha256 = f.read(32)

                compressed = f.read(stored_size)

                dctx = zstandard.ZstdDecompressor()

                decompressed = dctx.decompress(compressed, max_output_size=raw_size)

                manifest = json.loads(decompressed)

                data = manifest.get("document", manifest.get("project", {}))

            else:

                f.seek(0)

                data = json.loads(f.read().decode("utf-8"))



        project_name = data.get("projectName", "Project")

        assets = data.get("assets", [])

        video_path = assets[0].get("path") if assets else ""



        if not isinstance(data, dict) or not assets or not video_path:

            raise ValueError('Project must contain a source video asset')

        if not Path(video_path).is_file():
            name = Path(video_path).name
            clean_stem = Path(video_path).stem.split('_MULTI')[0].replace('_RAW', '')
            drift_parent = Path(drift_path).parent
            state = data.get('aiStudio', {})
            candidates = [
                drift_parent / name,
            ]
            if state.get('proxy_path'):
                candidates.insert(0, Path(state['proxy_path']))
            if (drift_parent / f"{project_name}_proxy_360p.mp4").is_file():
                candidates.insert(0, drift_parent / f"{project_name}_proxy_360p.mp4")
            if clean_stem and (drift_parent / f"{clean_stem}_proxy_360p.mp4").is_file():
                candidates.insert(0, drift_parent / f"{clean_stem}_proxy_360p.mp4")
            for p_cand in drift_parent.glob("*proxy_360p.mp4"):
                candidates.append(p_cand)
            for s_cand in state.get('sources') or []:
                if s_cand:
                    candidates.append(Path(s_cand))
            for pt in state.get('timelineParts') or []:
                if pt.get('camera_path'):
                    candidates.append(Path(pt['camera_path']))
            for c in candidates:
                if c.is_file():
                    video_path = str(c)
                    break



        source = assets[0]

        metadata = {'duration': float(source.get('durationUs', 0)) / 1_000_000,

                    'width': source.get('width', 1920), 'height': source.get('height', 1080),

                    'fps': source.get('fps', data.get('fps', 30))}

        model = cls(video_path=video_path, project_name=project_name, metadata=metadata)

        model.project_id = data.get("id", model.project_id)

        model.asset_id = assets[0].get('id', model.asset_id) if assets else model.asset_id

        model.width = data.get('width', model.width)

        model.height = data.get('height', model.height)

        model.fps = data.get('fps', model.fps)

        model.created_at = data.get('createdAt', model.created_at)

        model._source_document = copy.deepcopy(data)

        model._saved_path = str(Path(drift_path).resolve())

        model._saved_hash = hashlib.sha256(Path(drift_path).read_bytes()).hexdigest()



        # Restore words from transcript asset

        words = []

        if assets and "transcript" in assets[0] and "words" in assets[0]["transcript"]:

            t_words = assets[0]["transcript"]["words"]

            for idx, tw in enumerate(t_words):

                words.append({

                    "id": idx + 1,

                    "start": tw["startUs"] / 1_000_000.0,

                    "end": tw["endUs"] / 1_000_000.0,

                    "word": tw["text"],

                    "is_deleted": False,

                    "confidence": tw.get("confidence", 0.95)

                })

        model.set_transcript(words)



        # Restore cuts from Main Video track clips

        video_track = next((t for t in data.get("tracks", []) if t.get("type") == "Video"), None)

        if video_track and video_track.get("clips"):

            clips = video_track["clips"]

            keep_ranges = [(c["srcInUs"] / 1_000_000.0, c["srcOutUs"] / 1_000_000.0) for c in clips]

            for w in model.words:

                in_keep = any(w["start"] >= kr[0] - 0.05 and w["end"] <= kr[1] + 0.05 for kr in keep_ranges)

                if not in_keep:

                    w["is_deleted"] = True



        # Restore captions from Subtitle track

        sub_track = next((t for t in data.get("tracks", []) if t.get("type") == "Subtitle"), None)

        if sub_track and sub_track.get("clips"):

            sub_clip = sub_track["clips"][0]

            cues = sub_clip.get("subtitleCues", [])

            model.caption_cues = [{

                "id": i + 1,

                "start": c["startUs"] / 1_000_000.0,

                "end": c["endUs"] / 1_000_000.0,

                "text": c["text"],

                "word_count": len(c["text"].split())

            } for i, c in enumerate(cues)]



        # Preserve non-main tracks (e.g. B-roll, Music, Sound Effects added in Drift)

        model.other_tracks = [

            t for t in data.get("tracks", [])

            if t.get("id") != "track_video_main" and t.get("type") != "Subtitle"

        ]



        state = data.get('aiStudio', {})

        # Project is only read-only if non-studio tracks (B-roll, extra audio) were added in Drift Desktop

        model.read_only = bool(model.other_tracks) or (state.get('version') != 1 and bool(state))

        if not model.read_only and state:
            model.words = copy.deepcopy(state.get('words', []))
            model.timeline_order = list(state.get('timelineOrder', []) or [])
            model._normalize_timeline_order()
            model.silences = copy.deepcopy(state.get('silences', []))

            model.caption_cues = copy.deepcopy(state.get('captionCues', []))

            model.caption_style = state.get('captionStyle', 'bold_pop')

            model.caption_position_y = float(state.get('captionPosY', 0.82))

            model.caption_position_x = float(state.get('captionPosX', 0.50))

            model.caption_custom_styles = copy.deepcopy(state.get('captionCustomStyles', {}))
            model.caption_emphasis_groups = copy.deepcopy(state.get('captionEmphasisGroups', []) or [])

            model.tail_padding_sec = state.get('tailPaddingSec', 0.45)

            # Older projects never saved lead-in: fall back to the creator profile (as __init__ does), not 0.10 s.

            model.lead_in_sec = state.get('leadInSec', get_acoustic_settings().get('lead_in_sec', 0.015))

            if state.get('sentenceGapSec') is not None:

                model.sentence_gap_sec = state['sentenceGapSec']

            if state.get('intraSentenceClampSec') is not None:

                model.intra_sentence_clamp_sec = state['intraSentenceClampSec']

            if state.get('activePacingProfile'):

                model.active_pacing_profile = state['activePacingProfile']

            model.cut_edges = model._sanitize_cut_edges(state.get('cutEdges', []))

            model.audio_enhanced = state.get('audioEnhanced', False)

            comp_cfg = state.get('companionVideo') or {}
            if isinstance(comp_cfg, dict) and comp_cfg.get('path'):
                model.companion_video_path = str(comp_cfg['path'])
                try:
                    model.companion_sync_offset_sec = float(comp_cfg.get('syncOffsetSec', 0.0) or 0.0)
                except (TypeError, ValueError):
                    model.companion_sync_offset_sec = 0.0
                model.companion_mute_audio = bool(comp_cfg.get('muteAudio', True))
                f_mode = str(comp_cfg.get('fpsMode') or 'match_camera')
                model.companion_fps_mode = f_mode if f_mode in ('match_camera', 'preserve_screen') else 'match_camera'

            raw_parts = state.get('timelineParts') or []
            if isinstance(raw_parts, list):
                model.timeline_parts = copy.deepcopy(raw_parts)

            model._reconcile_loaded_duration()

            raw_brolls = state.get('brollClips') or []
            if isinstance(raw_brolls, list):
                model.broll_clips = copy.deepcopy(raw_brolls)
            raw_story = state.get('storyPlan')
            if isinstance(raw_story, dict):
                model.story_plan = copy.deepcopy(raw_story)
            raw_in_dir = state.get('inputProjectDir')
            if isinstance(raw_in_dir, str) and raw_in_dir.strip():
                model.input_project_dir = raw_in_dir.strip()

            model.sources = copy.deepcopy(state.get('sources'))
            model.clip_offsets = copy.deepcopy(state.get('clip_offsets'))
            model.proxy_path = state.get('proxy_path')
            if not model.sources and model.timeline_parts:
                model.sources = [pt['camera_path'] for pt in model.timeline_parts if pt.get('camera_path')]
                model.clip_offsets = [pt.get('raw_start', 0.0) for pt in model.timeline_parts]
            if not model.proxy_path:
                drift_parent = Path(drift_path).parent
                for p_cand in [
                    drift_parent / f"{project_name}_proxy_360p.mp4",
                    drift_parent / f"{Path(video_path).stem}_proxy_360p.mp4",
                ]:
                    if p_cand.is_file():
                        model.proxy_path = str(p_cand)
                        break
                if not model.proxy_path:
                    proxies = list(drift_parent.glob("*proxy_360p.mp4"))
                    if proxies:
                        model.proxy_path = str(proxies[0])

            model._settle_loaded_pauses()



        model._saved_path = str(Path(drift_path).resolve())

        try:

            model._saved_hash = hashlib.sha256(Path(drift_path).read_bytes()).hexdigest()

        except Exception:

            pass



        return model



