"""SRT STUDIO: single-word stream + emphasis phrase stitching (2026-11-12)."""
import unittest

from scriptcut.engine.caption_styler import (
    apply_emphasis_groups, pack_words_into_cues, suggest_emphasis_style, suggest_key_word_ids,
)


def words(text, start=0.0, step=0.3):
    return [{"id": i, "word": w, "start": round(start + i * step, 3), "end": round(start + i * step + 0.25, 3)}
            for i, w in enumerate(text.split())]


class OneWordPunchTests(unittest.TestCase):
    def test_one_word_per_cue(self):
        cues = pack_words_into_cues(words("I am a marine engineer."), "one_word_punch")
        self.assertEqual([c["text"] for c in cues], ["I", "am", "a", "marine", "engineer."])


class StitchTests(unittest.TestCase):
    def setUp(self):
        self.w = words("and if at all you know anything")
        self.cues = pack_words_into_cues(self.w, "one_word_punch")

    def test_group_becomes_one_emphasis_cue(self):
        out = apply_emphasis_groups(self.cues, [{"word_ids": [0, 1, 2, 3], "style": None, "key_word_ids": []}], "one_word_punch")
        self.assertEqual([c["text"] for c in out], ["and if at ALL", "you", "know", "anything"])
        self.assertTrue(out[0]["emphasis"])
        self.assertEqual(out[0]["key_word_ids"], [3])  # 'all' = longest non-filler word
        self.assertEqual(out[0]["emphasis_style"], "glow_serif_yellow")
        self.assertEqual([c["id"] for c in out], [1, 2, 3, 4])

    def test_broken_group_is_skipped_and_unstitch_resplits(self):
        cut = [c for c in self.cues if c["words"][0]["id"] != 2]  # word 2 cut in PROOF READ
        out = apply_emphasis_groups(cut, [{"word_ids": [0, 1, 2, 3]}], "one_word_punch")
        self.assertFalse(any(c.get("emphasis") for c in out))
        stitched = apply_emphasis_groups(self.cues, [{"word_ids": [0, 1]}], "one_word_punch")
        back = apply_emphasis_groups(stitched, [], "one_word_punch")
        self.assertEqual([c["text"] for c in back], [c["text"] for c in self.cues])

    def test_manual_cue_text_kept_when_words_unchanged(self):
        self.cues[5]["text"] = "KNOW\n(edited)"
        out = apply_emphasis_groups(self.cues, [{"word_ids": [0, 1]}], "one_word_punch")
        self.assertIn("KNOW\n(edited)", [c["text"] for c in out])

    def test_style_suggestions(self):
        n = words("we made 50 lakhs")
        self.assertEqual(suggest_emphasis_style(n, suggest_key_word_ids(n)), "zoom_hit")
        neg = words("it is not normal")
        self.assertEqual(suggest_emphasis_style(neg, [3]), "pop_strike")
        q = words("why not make content?")
        self.assertEqual(suggest_emphasis_style(q, [3]), "glow_serif_red")


class CapsAndKeyboardTests(unittest.TestCase):
    """2+ words in a box = emphasis phrase, CAPS = key words; Enter splits, Backspace joins."""

    def test_natural_case_stream_and_caps_tokens(self):
        cues = pack_words_into_cues(words("Merchant navy profession"), "one_word_punch")
        self.assertEqual([c["text"] for c in cues], ["Merchant", "navy", "profession"])
        from scriptcut.engine.caption_styler import is_caps_token
        self.assertTrue(is_caps_token("NAVY")) and self.assertTrue(is_caps_token("I'M"))
        self.assertFalse(is_caps_token("I"))
        self.assertFalse(is_caps_token("50"))

    def test_caps_drive_keys_and_recase(self):
        from scriptcut.engine.caption_styler import key_ids_from_text, recase_text
        w = words("merchant navy profession")
        cue = {"text": "MERCHANT NAVY\nprofession", "words": w}
        self.assertEqual(key_ids_from_text(cue), [0, 1])
        self.assertEqual(recase_text(cue["text"], w, [1]), "merchant NAVY\nprofession")

    def test_model_split_join(self):
        from scriptcut.engine.drift_schema import DriftProjectModel
        m = DriftProjectModel.__new__(DriftProjectModel)
        m.caption_style, m.caption_emphasis_groups = "one_word_punch", []
        m.caption_cues = pack_words_into_cues(words("you know merchant navy profession"), "one_word_punch")
        m.edit_caption_structure("join", 3)           # Backspace at the start of "navy"
        r = m.edit_caption_structure("join", 3)       # ...and of "profession"
        self.assertEqual(r["focus_index"], 2)
        c = m.caption_cues[2]
        self.assertTrue(c["emphasis"])
        c["text"] = "MERCHANT NAVY profession"
        m.refresh_emphasis_from_cues()
        self.assertEqual(m.caption_cues[2]["key_word_ids"], [2, 3])
        r = m.edit_caption_structure("split", 2, len("MERCHANT NAVY"))   # Enter after NAVY
        self.assertEqual([x["text"] for x in m.caption_cues[2:4]], ["MERCHANT NAVY", "profession"])
        self.assertTrue(m.caption_cues[2]["emphasis"])
        self.assertFalse(m.caption_cues[3].get("emphasis"))
        self.assertEqual(r, {"focus_index": 3, "focus_caret": 0})
        with self.assertRaises(ValueError):
            m.edit_caption_structure("join", 0)


class KeyWordEntryTests(unittest.TestCase):
    """Each key word of a phrase can enter its own way: MERCHANT types in, NAVY pops."""

    def test_entries_saved_kept_and_exported(self):
        from scriptcut.engine.drift_schema import DriftProjectModel
        m = DriftProjectModel.__new__(DriftProjectModel)
        m.caption_style, m.caption_emphasis_groups = "one_word_punch", []
        m.caption_cues = pack_words_into_cues(words("you know merchant navy profession"), "one_word_punch")
        m.edit_caption_structure("join", 3); m.edit_caption_structure("join", 3)
        m.caption_cues[2]["text"] = "MERCHANT NAVY profession"
        m.refresh_emphasis_from_cues()
        m.update_emphasis(2, entry_word_id=2, entry="type")
        m.update_emphasis(2, entry_word_id=3, entry="pop")
        self.assertEqual(m.caption_cues[2]["key_entries"], {"2": "type", "3": "pop"})
        m.caption_cues[2]["text"] = "MERCHANT NAVY profession,"   # a later text edit keeps the entries
        m.refresh_emphasis_from_cues()
        self.assertEqual(m.caption_cues[2]["key_entries"], {"2": "type", "3": "pop"})
        m.update_emphasis(2, entry_word_id=3, entry="style")      # back to the style's own entry
        self.assertEqual(m.caption_cues[2]["key_entries"], {"2": "type"})
        with self.assertRaises(ValueError):
            m.update_emphasis(2, entry_word_id=2, entry="wobble")

    def test_burner_animates_and_sounds_each_word(self):
        import importlib.util, pathlib
        path = pathlib.Path(__file__).resolve().parents[2] / "VIDEO EDITOR AGENTS/.claude/skills/video-captions-burn/scripts/dynamic_captions.py"
        if not path.exists():
            self.skipTest("caption burner not found")
        import sys
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location("dynamic_captions_t", path); dc = importlib.util.module_from_spec(spec); spec.loader.exec_module(dc)
        ws = [[0.0, 0.3, "you"], [0.3, 0.6, "know"], [0.6, 0.9, "merchant"], [0.9, 1.2, "navy"], [1.2, 1.6, "profession"]]
        cap = dc.DynamicCaptions(ws, None, 1080, 1920, "one_punch",
                                 locked=[{"first": 2, "last": 4, "key": [2, 3], "style": "glow_serif_yellow", "key_entries": ["type", "pop"]}])
        card = next(c for c in cap.cards if c["kind"] == "emph")
        self.assertEqual(card["entries"], {2: "type", 3: "pop"})
        snd = [(round(t, 2), k) for t, k, *_ in cap.sfx_events() if 0.55 < t < 1.0]
        self.assertEqual(snd, [(0.6, "typing"), (0.9, "pop_big")])


class HoldTests(unittest.TestCase):
    """STARTLED stays on screen while the next box plays below it."""

    def test_hold_box_count(self):
        from scriptcut.engine.caption_styler import hold_box_count
        cs = [{"text": "STARTLED is that why"}, {"text": "PEOPLE take a break."}, {"text": "next"}, {"text": "more"}]
        self.assertEqual(hold_box_count(cs, 0, "next"), 1)
        self.assertEqual(hold_box_count(cs, 0, "next2"), 2)
        self.assertEqual(hold_box_count(cs, 0, "sentence"), 1)   # ends at "break."
        self.assertEqual(hold_box_count(cs, 3, "next"), 0)       # nothing after the last box
        self.assertEqual(hold_box_count(cs, 0, None), 0)

    def test_model_and_burner_hold(self):
        from scriptcut.engine.drift_schema import DriftProjectModel
        m = DriftProjectModel.__new__(DriftProjectModel)
        m.caption_style, m.caption_emphasis_groups = "one_word_punch", []
        m.caption_cues = pack_words_into_cues(words("startled is that why people take break"), "one_word_punch")
        m.stitch_emphasis([0, 1, 2, 3]); m.stitch_emphasis([4, 5, 6])
        m.update_emphasis(0, hold="next")
        self.assertEqual(m.caption_cues[0]["hold"], "next")
        with self.assertRaises(ValueError):
            m.update_emphasis(0, hold="forever")
        m.caption_cues[0]["text"] = "STARTLED is that why"; m.refresh_emphasis_from_cues()
        self.assertEqual(m.caption_cues[0]["hold"], "next")          # survives a text edit
        import importlib.util, pathlib, sys
        path = pathlib.Path(__file__).resolve().parents[2] / "VIDEO EDITOR AGENTS/.claude/skills/video-captions-burn/scripts/dynamic_captions.py"
        if not path.exists():
            self.skipTest("caption burner not found")
        sys.path.insert(0, str(path.parent))
        spec = importlib.util.spec_from_file_location("dynamic_captions_h", path); dc = importlib.util.module_from_spec(spec); spec.loader.exec_module(dc)
        ws = [[w["start"], w["end"], w["word"]] for w in words("startled is that why people take break")]
        cap = dc.DynamicCaptions(ws, None, 1080, 1920, "one_punch", locked=[
            {"first": 0, "last": 3, "key": [0, 0], "style": "glow_serif_yellow", "hold_until_word": 6},
            {"first": 4, "last": 6, "key": [4, 4], "style": "glow_serif_yellow"}])
        held = next(c for c in cap.cards if c.get("hold_until"))
        second = next(n for n, c in enumerate(cap.cards) if c["kind"] == "emph" and c["big"] == [4])
        t = cap.cards[second]["start"] + 0.1
        self.assertEqual(cap._held_at(t, second), cap.cards.index(held))            # pinned during PEOPLE
        self.assertIsNone(cap._held_at(held["hold_until"] + 0.01, None))            # gone afterwards
        self.assertIsNotNone(cap.overlay(t))


class EmphasisJsonTests(unittest.TestCase):
    """<video>_emphasis.json: short list of the creator's emphasis sentences next to the exported video."""

    def test_short_file_next_to_video(self):
        import json, tempfile, pathlib
        from scriptcut.engine.drift_schema import DriftProjectModel
        from scriptcut.engine import caption_export
        m = DriftProjectModel.__new__(DriftProjectModel)
        m.caption_style, m.caption_emphasis_groups, m.video_path = "one_word_punch", [], "x.mp4"
        m.caption_cues = pack_words_into_cues(words("startled is that why people take break"), "one_word_punch")
        m.stitch_emphasis([0, 1, 2, 3]); m.stitch_emphasis([4, 5, 6])
        m.update_emphasis(0, hold="next"); m.update_emphasis(4, entry_word_id=4, entry="pop")
        m.sync_caption_cues = lambda: False
        m.compute_keep_segments = lambda: [{"start": 0.0, "end": 10.0}]
        with tempfile.TemporaryDirectory() as tmp:
            out = caption_export.export_emphasis(m, video_file=str(pathlib.Path(tmp) / "VID_v3.mp4"))
            self.assertEqual(out.name, "VID_v3_emphasis.json")
            d = json.loads(out.read_text(encoding="utf-8"))
        s1, s2 = d["emphasis_sentences"]
        self.assertEqual(s1["big_words"], ["STARTLED"])
        self.assertEqual(s1["hold"]["mode"], "next")
        self.assertEqual(s1["hold"]["through"], ["PEOPLE take break"])
        self.assertEqual(s2["word_effects"], {"PEOPLE": "pop"})
        self.assertNotIn("words", d)                      # short: no word-by-word dump


if __name__ == "__main__":
    unittest.main()
