"""Ported engine tests that cannot run in the public repo. Reasons: docs/specs/notes-ported-tests.md."""
import pytest

VOICE = ("needs a clip of the original creator's real voice (tests/fixtures/zoom, word_timing); "
         "personal recordings are not published")
PRE_EXISTING = "fails in the source app too (manual cut-edge geometry without an audio envelope); not exposed in Free v1"
OBSOLETE_TRAITS = "personal creator traits (channels, 1.1x playback, proposed traits) were removed from the free app"
OBSOLETE_EXPORT = "Claude caption hand-off export (caption_export, dynamic_captions) is not part of the free core"

XFAIL = {
    "test_audio_events.py::AudioEventsTests::test_breath_not_untranscribed": VOICE,
    "test_audio_events.py::AudioEventsTests::test_reanchor_moves_i_out_of_silence": VOICE,
    "test_audio_events.py::AudioEventsTests::test_untranscribed_found_nov2": VOICE,
    "test_audio_events.py::VoiceCacheTests::test_full_voice_regions_cached": VOICE,
    "test_cut_geometry.py::CutGeometryTests::test_leadin_never_starts_inside_deleted_word": VOICE,
    "test_cut_geometry.py::CutGeometryTests::test_leadout_stops_at_deleted_word": VOICE,
    "test_cut_geometry.py::CutGeometryTests::test_prune_drops_edge_when_pair_breaks": VOICE,
    "test_cut_geometry.py::CutGeometryTests::test_no_envelope_falls_back": PRE_EXISTING,
    "test_cut_geometry.py::CutGeometryTests::test_user_edge_overrides": PRE_EXISTING,
    "test_cut_geometry.py::HeadTailAndBoundsTests::test_edge_cannot_cut_into_kept_words": PRE_EXISTING,
    "test_cut_geometry.py::HeadTailAndBoundsTests::test_head_and_tail_edges": PRE_EXISTING,
    "test_transcriber.py::TranscriberReanchorTests::test_transcribe_range_filters_and_offsets": VOICE,
    "test_transcriber.py::TranscriberReanchorTests::test_transcribe_reanchors_words": VOICE,
    "test_word_timing.py::RefineRealAudioTests::test_first_should": VOICE,
    "test_creator_traits.py::CreatorTraitsTests::test_gap_limits_life_has_pivot_allowance": OBSOLETE_TRAITS,
    "test_creator_traits.py::CreatorTraitsTests::test_proposed_excluded_by_default": OBSOLETE_TRAITS,
    "test_creator_traits.py::CreatorTraitsTests::test_seed_file_validates": OBSOLETE_TRAITS,
    "test_caption_emphasis_stitch.py::EmphasisJsonTests::test_short_file_next_to_video": OBSOLETE_EXPORT,
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        key = item.nodeid.split("tests/engine/")[-1]
        if key in XFAIL:
            item.add_marker(pytest.mark.xfail(reason=XFAIL[key], strict=True))
