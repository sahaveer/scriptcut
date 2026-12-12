"""
Creator Profile Loader & Synchronization Utility
Single Source of Truth for editorial taste preferences, acoustic buffers,
multi-take head-turn handling, and hardware defaults.
"""

from typing import Dict, Any


DEFAULT_PROFILE = {
    "creator_id": "default",
    "version": "1.2.0",
    "default_pacing_profile": "natural",
    "acoustic_buffers": {
        "active_mode": "tight",
        "sentence_tail_padding_sec": 0.020,
        "clause_tail_padding_sec": 0.020,
        "default_tail_padding_sec": 0.020,
        "lead_in_sec": 0.015,
        "sentence_gap_sec": 0.000,
        "intra_sentence_clamp_sec": 0.030,
        "min_silence_cut_threshold_sec": 0.750,
        "min_retained_silence_gap_sec": 0.030,
        "micro_crossfade_ms": 4,
    },
    "transcription_engine": {
        "backend": "faster-whisper",
        "model": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
        "device": "cpu",
        "compute_type": "int8",
        "vad_filter": False,  # Raw acoustic truth: never drop false starts, repetitions, or quiet sentence openers (INV-011)
        "word_timestamps": True,
        "condition_on_previous_text": False,
        "env_overrides": ["SCRIPTCUT_MODEL", "DRIFT_WHISPER_COMPUTE_TYPE"],
    },
    "multi_take_and_head_turns": {
        "avoid_head_turn_repetitions": True,
        "default_take_preference": "latest_take",
        "split_stitch_d004": {"enabled": True}
    },
    "hardware_and_export": {
        "preferred_video_encoder": "hevc_nvenc",
        "hevc_tag": "hvc1",
        "faststart": True,
        "stereo_master": True,
        "fast_seek_enabled": True,
    },
    "workflow_safety": {
        "pre_modification_state_preservation_d005": True,
        "undo_history_steps": 50,
    }
}

def _with_gap_limits(profile: Dict[str, Any]) -> Dict[str, Any]:
    from scriptcut.engine.creator_traits import gap_limits
    return {**profile, "gap_limits": gap_limits()}


def load_creator_profile() -> Dict[str, Any]:
    """Built-in generic profile. The free app reads no personal profile files."""
    return _with_gap_limits(DEFAULT_PROFILE)


def get_acoustic_settings() -> Dict[str, float]:
    """Return active acoustic padding parameters."""
    profile = load_creator_profile()
    return profile.get("acoustic_buffers", DEFAULT_PROFILE["acoustic_buffers"])
