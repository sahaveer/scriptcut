"""Neutral caption-stream fields: retranscribed caption words, seams, per-word entries, style fields."""
import pytest

from scriptcut.engine.caption_styler import apply_emphasis_groups
from scriptcut.engine.drift_schema import DriftProjectModel
from tests.server.helpers import META, SILENCES, WORDS


@pytest.fixture
def model(tmp_path):
    (tmp_path / "v.mp4").write_bytes(b"")
    m = DriftProjectModel(str(tmp_path / "v.mp4"), project_name="t", aspect_ratio="9:16", metadata=dict(META))
    m.set_transcript([dict(w) for w in WORDS], [dict(s) for s in SILENCES])
    m.audio_envelope, m._envelope_tried = None, True
    m.caption_style = "bold_pop"
    m.repack_caption_cues()
    return m


def test_defaults(model):
    assert model.caption_transcript_words is None
    assert model.caption_seam_word_ids == [] and model.caption_word_entries == {}
    assert model.caption_style_fields == {}
    assert [w["id"] for w in model.caption_source_words()] == [w["id"] for w in model.ordered_words()]


def test_sync_keeps_retranscribed_caption_words(model):
    model.caption_transcript_words = [dict(w, id=100 + i) for i, w in enumerate(model.words[:4])]
    model.repack_caption_cues()
    assert model.sync_caption_cues() is False
    assert [w["id"] for c in model.caption_cues for w in c["words"]][:4] == [100, 101, 102, 103]
    assert model.caption_cues_in_sync() is True


def test_cutting_a_word_leaves_retranscribed_captions_alone(model):
    model.caption_transcript_words = [dict(w, id=100 + i) for i, w in enumerate(model.words[:4])]
    model.repack_caption_cues()
    model.cut_words([2], True)
    assert model.sync_caption_cues() is False
    assert [w["id"] for c in model.caption_cues for w in c["words"]] == [100, 101, 102, 103]


def test_seam_word_ids_break_retranscribed_cues(model):
    model.caption_transcript_words = [dict(w, id=100 + i) for i, w in enumerate(model.words[:4])]
    model.caption_seam_word_ids = [102]
    model.repack_caption_cues()
    firsts = [c["words"][0]["id"] for c in model.caption_cues]
    assert 102 in firsts


def test_word_entries_reach_cues(model):
    model.caption_word_entries = {"2": "pop", "3": "not-an-entry"}
    model.repack_caption_cues()
    cue = next(c for c in model.caption_cues if 2 in [w["id"] for w in c["words"]])
    assert cue["key_entries"] == {"2": "pop"}
    others = [c for c in model.caption_cues if 2 not in [w["id"] for w in c["words"]]]
    assert all("key_entries" not in c for c in others)


def test_word_entries_reach_emphasis_cues(model):
    model.caption_word_entries = {"6": "punch"}
    model.stitch_emphasis([5, 6], key_word_ids=[5])
    cue = next(c for c in model.caption_cues if c.get("emphasis"))
    assert cue["key_entries"].get("6") == "punch"


def test_apply_emphasis_groups_without_entries_is_unchanged(model):
    cues = model.caption_cues
    assert apply_emphasis_groups(cues, [], "bold_pop") == apply_emphasis_groups(cues, [], "bold_pop",
                                                                                 word_entries={})
