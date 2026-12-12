"""
Pacing profiles.

User-facing levels (ScriptCut Free): Tight, Natural, Relaxed.
- tight    : 0 ms butt cuts at cut points, pauses >= 0.75 s cut
- natural  : 1-frame (30 ms) pocket at sentence cuts, pauses >= 0.75 s cut
- relaxed  : generous lead-in / tail buffers, documentary pacing
Older project files used other keys; unknown keys fall back to "natural".
"""

from typing import Dict, Any, List

PACING_PROFILES: Dict[str, Dict[str, Any]] = {
    "tight": {
        "id": "tight",
        "name": "Tight",
        "tagline": "0ms butt-cuts on cuts, normal word gaps <= 0.7s preserved",
        "target_cuts_per_10s": 6.0,
        "silence_cut_threshold_sec": 0.75,
        "lead_in_sec": 0.015,
        "tail_padding_sec": 0.020,
        "sentence_gap_sec": 0.000,
        "intra_sentence_clamp_sec": 0.030,
        "cut_breaths": False,
        "playback_speed": 1.0,
        "target_wpm": 215,
        "audio_preset": "voice_punchy",
        "target_lufs": -14.0,
        "target_lra": 2.0,
        "recommended_caption": "bold_pop",
        "description": "Preserves normal word gaps <= 0.7s, cuts pauses >= 0.75s, 15ms lead-in, 20ms tail, 0ms sentence butt-cuts on cuts."
    },
    "natural": {
        "id": "natural",
        "name": "Natural",
        "tagline": "30ms (1-frame) micro-pocket, natural breathing & pauses <= 0.7s preserved",
        "target_cuts_per_10s": 3.5,
        "silence_cut_threshold_sec": 0.75,
        "lead_in_sec": 0.030,
        "tail_padding_sec": 0.035,
        "sentence_gap_sec": 0.030,
        "intra_sentence_clamp_sec": 0.040,
        "cut_breaths": False,
        "playback_speed": 1.0,
        "target_wpm": 213,
        "audio_preset": "voice_punchy",
        "target_lufs": -14.2,
        "target_lra": 3.0,
        "recommended_caption": "hybrid_serif_accent",
        "description": "Preserves natural breathing room and dramatic pauses <= 0.7s, cuts prolonged dead air >= 0.75s, 30ms (1-frame) sentence boundary."
    },
    "relaxed": {
        "id": "relaxed",
        "name": "Relaxed",
        "tagline": "Deliberate, whitespace-heavy, vocal breaths preserved",
        "target_cuts_per_10s": 3.7,
        "silence_cut_threshold_sec": 0.40,
        "lead_in_sec": 0.15,
        "tail_padding_sec": 0.38,
        "target_wpm": 245,
        "audio_preset": "voice_punchy",
        "target_lufs": -14.1,
        "target_lra": 2.5,
        "recommended_caption": "premium_documentary",
        "description": "Generous 400ms pause threshold and extended tail buffers to retain speaker gravitas, quiet reflections, and documentary pacing."
    },
    "poetic_single_take": {
        "id": "poetic_single_take",
        "name": "Single take",
        "tagline": "Unbroken human rhythm; all visual pacing driven by kinetic text",
        "target_cuts_per_10s": 0.2,
        "silence_cut_threshold_sec": 999.0,  # Never cut silences automatically
        "lead_in_sec": 0.15,
        "tail_padding_sec": 0.45,
        "target_wpm": 275,
        "audio_preset": "voice_natural",
        "target_lufs": -14.5,
        "target_lra": 4.0,
        "recommended_caption": "wall_text_poetic",
        "description": "Leaves video uncut as a single take. Preserves the full conversational stream while enabling expressive kinetic typography."
    }
}


# Keys used by older project files (kept so they still load).
PACING_PROFILES["tutorial_explainer"] = PACING_PROFILES["natural"]
PACING_PROFILES["premium_documentary"] = PACING_PROFILES["relaxed"]

LEVELS = ("tight", "natural", "relaxed")


def get_pacing_profiles() -> Dict[str, Dict[str, Any]]:
    """Return catalog of available pacing profiles."""
    return PACING_PROFILES

def apply_pacing_profile(project: Any, profile_key: str) -> Dict[str, Any]:
    """
    Apply pacing profile parameters to an active DriftProjectModel instance.
    - Sets tail_padding_sec
    - Slices or restores silences based on profile threshold
    - Updates caption preset suggestion if currently default
    """
    profile = PACING_PROFILES.get(profile_key, PACING_PROFILES["natural"])
    
    # 1. Push all four acoustic parameters onto the project so compute_cut_intervals
    #    actually honors the chosen profile instead of using legacy defaults.
    project.tail_padding_sec = round(profile["tail_padding_sec"], 3)
    project.lead_in_sec = round(profile.get("lead_in_sec", 0.015), 3)
    project.sentence_gap_sec = round(profile.get("sentence_gap_sec", 0.0), 3)
    project.intra_sentence_clamp_sec = round(profile.get("intra_sentence_clamp_sec", 0.0), 3)

    # 2. Apply silence cutting rules
    # Breath chips (kind="breath", 150–350 ms sub-threshold) and normal word gaps
    # (<= 0.7s, < 0.75s) stay kept unless cut_breaths is explicitly True on the profile
    # or the silence belongs to a deleted sentence (`deleted_with_words`).
    thresh = profile["silence_cut_threshold_sec"]
    cut_breaths = bool(profile.get("cut_breaths", thresh < 0.5))
    if thresh >= 900.0:
        # Single-take: restore all silences
        for s in project.silences:
            s["is_deleted"] = False
            s.pop("deleted_with_words", None)
    else:
        sent_thresh = profile.get("sentence_cut_threshold_sec")
        word_thresh = profile.get("word_cut_threshold_sec")
        ordered = sorted((w for w in project.words if not w.get("is_deleted")), key=lambda w: w["start"])
        for s in project.silences:
            if s.get("deleted_with_words"):
                s["is_deleted"] = True
                continue
            duration = round(float(s.get("end", 0.0)) - float(s.get("start", 0.0)), 3)
            kind = s.get("kind", "silence")
            if sent_thresh is not None and word_thresh is not None:
                # Traits profile: every chip (silence or breath-length) obeys the creator's gap ceilings.
                prev = [w for w in ordered if w["end"] <= float(s.get("start", 0.0)) + 0.05]
                at_sentence_end = bool(prev) and str(prev[-1].get("word", "")).strip().endswith((".", "?", "!", "…"))
                s["is_deleted"] = duration > (sent_thresh if at_sentence_end else word_thresh)
            elif kind == "breath":
                s["is_deleted"] = cut_breaths
            else:
                s["is_deleted"] = (duration >= thresh)
            
    # Record active profile on project
    project.active_pacing_profile = profile_key
    
    # Calculate resultant stats
    keeps = project.compute_keep_segments()
    total_dur = sum(k["end"] - k["start"] for k in keeps) if keeps else 0.0
    cuts_count = max(0, len(keeps) - 1)
    actual_cuts_per_10s = round((cuts_count / (total_dur / 10.0)), 2) if total_dur > 0 else 0.0
    
    return {
        "success": True,
        "profile_key": profile_key,
        "profile_name": profile["name"],
        "tail_padding_sec": project.tail_padding_sec,
        "silence_cut_threshold_sec": thresh,
        "clips_count": len(keeps),
        "total_duration_sec": round(total_dur, 2),
        "actual_cuts_per_10s": actual_cuts_per_10s,
        "target_cuts_per_10s": profile["target_cuts_per_10s"],
        "target_lufs": profile["target_lufs"]
    }
