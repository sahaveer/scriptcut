import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.engine.legacy_server import server
from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine.pacing_profiles import PACING_PROFILES, apply_pacing_profile

META = {"duration": 25.0, "fps": 30.0, "width": 1080, "height": 1920}


def make_gap_model(folder: Path) -> DriftProjectModel:
    video = folder / "clip.mp4"
    video.write_bytes(b"")
    model = DriftProjectModel(str(video), project_name="gap_test", aspect_ratio="9:16", metadata=META)
    # Build mid-sentence gaps of 0.20s, 0.30s, 0.50s, 0.72s, 0.74s, 0.75s (1.15 - 0.40 float edge), 0.95s
    words = [
        {"id": 1, "word": "This", "start": 0.50, "end": 0.90, "is_deleted": False},
        # 0.20s gap (0.90 -> 1.10)
        {"id": 2, "word": "is", "start": 1.10, "end": 1.40, "is_deleted": False},
        # 0.30s gap (1.40 -> 1.70)
        {"id": 3, "word": "a", "start": 1.70, "end": 2.00, "is_deleted": False},
        # 0.50s gap (2.00 -> 2.50)
        {"id": 4, "word": "normal", "start": 2.50, "end": 2.90, "is_deleted": False},
        # 0.72s gap (2.90 -> 3.62) -> displayed as 0.7s
        {"id": 5, "word": "gap", "start": 3.62, "end": 4.00, "is_deleted": False},
        # 0.74s gap (4.00 -> 4.74) -> displayed as 0.7s
        {"id": 6, "word": "here", "start": 4.74, "end": 5.40, "is_deleted": False},
        # Exact 0.75s float-subtraction boundary: use raw 0.40 -> 1.15 shifted by +6.0? Better: test 0.40 -> 1.15 directly too;
        # here use 5.40 -> 6.15 (0.75s) -> displayed as 0.8s
        {"id": 7, "word": "before", "start": 6.15, "end": 6.55, "is_deleted": False},
        # 0.95s dead air (6.55 -> 7.50) -> displayed as 1.0s
        {"id": 8, "word": "pause.", "start": 7.50, "end": 8.00, "is_deleted": False},
    ]
    model.set_transcript(words, [])
    return model


class SilenceThresholdAndSentenceCutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=__import__("scriptcut.config", fromlist=["paths"]).paths().temp)
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def test_tight_and_natural_preserve_gaps_up_to_0_7s(self):
        self.assertEqual(PACING_PROFILES["tight"]["silence_cut_threshold_sec"], 0.75)
        self.assertEqual(PACING_PROFILES["tutorial_explainer"]["silence_cut_threshold_sec"], 0.75)
        self.assertFalse(PACING_PROFILES["tight"]["cut_breaths"])
        self.assertFalse(PACING_PROFILES["tutorial_explainer"]["cut_breaths"])

        for profile_key in ("tight", "natural", "tutorial_explainer"):
            model = make_gap_model(self.folder)
            apply_pacing_profile(model, profile_key)

            by_start = {round(s["start"], 2): s for s in model.silences}
            # Leading 0.50s (0.0 -> 0.50) and all <= 0.74s inter-word gaps MUST remain kept
            for kept_start in (0.0, 0.9, 1.4, 2.0, 2.9, 4.0):
                self.assertFalse(
                    by_start[kept_start]["is_deleted"],
                    f"{profile_key} unexpectedly deleted silence at {kept_start}: {by_start[kept_start]}",
                )
            # Only >= 0.75s silences should be deleted
            for cut_start in (5.4, 6.55):
                self.assertTrue(
                    by_start[cut_start]["is_deleted"],
                    f"{profile_key} failed to delete >= 0.75s silence at {cut_start}",
                )

            keeps = model.compute_keep_segments()
            # Kept segments must cover continuous span from word 1 through word 6 (no clamping across 0.2..0.74s gaps!)
            covering = [k for k in keeps if k["start"] <= 0.50 and k["end"] >= 5.40]
            self.assertEqual(
                len(covering), 1,
                f"{profile_key} secretly cut/clamped normal <= 0.7s gaps in keeps: {keeps}",
            )

            # And manually restoring a >= 0.75s silence must stay intact (not overridden by needs_intra_clamp)
            target_sil = by_start[6.55]
            target_sil["is_deleted"] = False
            keeps_after_restore = model.compute_keep_segments()
            covering_restored = [k for k in keeps_after_restore if k["start"] <= 6.20 and k["end"] >= 7.80]
            self.assertEqual(
                len(covering_restored), 1,
                f"{profile_key} silently clamped user-restored 0.95s silence chip: {keeps_after_restore}",
            )

    def test_un_chipped_synthetic_gaps_under_0_75s_never_clamped_while_long_gaps_are(self):
        video = self.folder / "clip.mp4"
        video.write_bytes(b"")
        model = DriftProjectModel(str(video), project_name="syn", aspect_ratio="9:16", metadata=META)
        model.set_transcript([
            {"id": 1, "word": "Hello", "start": 0.20, "end": 0.60, "is_deleted": False},
            # 0.50s gap -> should NEVER be clamped
            {"id": 2, "word": "my", "start": 1.10, "end": 1.30, "is_deleted": False},
            # 0.90s gap -> no silences entry below, so un-chipped prolonged gap SHOULD still clamp
            {"id": 3, "word": "friend.", "start": 2.20, "end": 2.70, "is_deleted": False},
        ], [])
        apply_pacing_profile(model, "tight")
        # Simulate un-chipped gaps (e.g. unit fixture without silence entries)
        model.silences = []
        keeps = model.compute_keep_segments()
        self.assertTrue(
            any(k["start"] <= 0.20 and k["end"] >= 1.30 for k in keeps),
            f"0.50s mid-sentence gap was clamped under TIGHT: {keeps}",
        )
        # 0.90s un-chipped mid-sentence gap should clamp cleanly (leaving 2 keeps)
        self.assertEqual(len(keeps), 2)

    def test_reordered_timeline_also_preserves_gaps_up_to_0_7s(self):
        video = self.folder / "clip.mp4"
        video.write_bytes(b"")
        model = DriftProjectModel(str(video), project_name="reord", aspect_ratio="9:16", metadata=META)
        model.set_transcript([
            {"id": 1, "word": "First", "start": 0.20, "end": 0.50, "is_deleted": False},
            # 0.30s normal gap
            {"id": 2, "word": "sentence.", "start": 0.80, "end": 1.30, "is_deleted": False},
            {"id": 3, "word": "Second", "start": 1.60, "end": 1.90, "is_deleted": False},
            # 0.70s normal gap inside moved sentence
            {"id": 4, "word": "sentence", "start": 2.60, "end": 3.00, "is_deleted": False},
            # 0.90s prolonged pause
            {"id": 5, "word": "end.", "start": 3.90, "end": 4.30, "is_deleted": False},
        ], [])
        model.move_words_span([3, 4, 5], 1, position="before")
        apply_pacing_profile(model, "tight")
        keeps = model.compute_keep_segments()
        # Words 3 and 4 spanning 1.60..3.00 (0.70s gap between them) must stay in one continuous keep segment
        self.assertTrue(
            any(k["start"] <= 1.60 and k["end"] >= 3.00 for k in keeps),
            f"Reordered 0.70s gap was unexpectedly clamped: {keeps}",
        )

    def test_cut_silences_default_and_float_precision_and_api_default(self):
        video = self.folder / "clip.mp4"
        video.write_bytes(b"")
        model = DriftProjectModel(str(video), project_name="sil_def", aspect_ratio="9:16", metadata=META)
        # Note 0.40 -> 1.15 triggers exact IEEE-754 1.15 - 0.40 == 0.7499999999999999!
        model.set_transcript([
            {"id": 1, "word": "Intro", "start": 0.10, "end": 0.40, "is_deleted": False},
            # 0.75s exact float edge (displays 0.8s) -> MUST cut
            {"id": 2, "word": "words", "start": 1.15, "end": 1.50, "is_deleted": False},
            # 0.74s (displays 0.7s) -> MUST keep
            {"id": 3, "word": "after", "start": 2.24, "end": 2.60, "is_deleted": False},
            # 0.70s -> MUST keep
            {"id": 4, "word": "normal.", "start": 3.30, "end": 3.70, "is_deleted": False},
            # 1.00s after sentence end (<= 1.2s) -> MUST keep via preserve_sentence_pauses
            {"id": 5, "word": "Next", "start": 4.70, "end": 5.10, "is_deleted": False},
            # 1.40s mid-sentence -> MUST cut
            {"id": 6, "word": "part.", "start": 6.50, "end": 7.00, "is_deleted": False},
        ], [])
        model.cut_silences()
        by_start = {round(s["start"], 2): s for s in model.silences}
        self.assertTrue(by_start[0.4]["is_deleted"], "0.75s (1.15-0.4) should be cut by default cut_silences()")
        self.assertFalse(by_start[1.5]["is_deleted"], "0.74s gap (shown as 0.7s) should be ignored by cut_silences()")
        self.assertFalse(by_start[2.6]["is_deleted"], "0.70s gap should be ignored by cut_silences()")
        self.assertFalse(by_start[3.7]["is_deleted"], "1.0s pause after period <= 1.2s should stay kept")
        self.assertTrue(by_start[5.1]["is_deleted"], "1.40s pause should be cut")

        # Restore and verify apply_ai_smart_draft uses 0.75s as well
        model.restore_all()
        with patch("scriptcut.engine.retake_detector.detect_retakes", return_value={"flagged_word_ids": []}):
            model.apply_ai_smart_draft()
        by_start = {round(s["start"], 2): s for s in model.silences}
        self.assertFalse(by_start[1.5]["is_deleted"])
        self.assertFalse(by_start[2.6]["is_deleted"])
        self.assertTrue(by_start[0.4]["is_deleted"])
        self.assertTrue(by_start[5.1]["is_deleted"])

        # Verify FastAPI /api/cut_silences default min_duration == 0.75
        model.restore_all()
        drift_path = self.folder / "api_def.drift"
        model.save_to_drift_file(str(drift_path))
        prev_proj, prev_file = server.CURRENT_PROJECT, server.CURRENT_DRIFT_FILE
        try:
            server.CURRENT_PROJECT = model
            server.CURRENT_DRIFT_FILE = str(drift_path)
            client = TestClient(server.app)
            resp = client.post("/api/cut_silences", json={})
            self.assertEqual(resp.status_code, 200)
            api_sil = {round(s["start"], 2): s for s in resp.json()["silences"]}
            self.assertFalse(api_sil[1.5]["is_deleted"])
            self.assertFalse(api_sil[2.6]["is_deleted"])
            self.assertTrue(api_sil[0.4]["is_deleted"])
        finally:
            server.CURRENT_PROJECT, server.CURRENT_DRIFT_FILE = prev_proj, prev_file

    def test_sentence_strikethrough_cascades_0_3s_silences_and_restores_cleanly(self):
        video = self.folder / "clip.mp4"
        video.write_bytes(b"")
        model = DriftProjectModel(str(video), project_name="sent_cut", aspect_ratio="9:16", metadata=META)
        # Timeline:
        # [0.0..0.3 sil0 intro] "First" [0.3 sil1] "take." [0.3 sil2]
        # "Second" [0.3 sil3] "middle" [0.3 sil4] "take." [0.4 sil5]
        # "Third." [0.5 sil6 trailing]
        model.raw_duration = 5.1
        model.set_transcript([
            {"id": 1, "word": "First", "start": 0.30, "end": 0.80, "is_deleted": False},
            {"id": 2, "word": "take.", "start": 1.10, "end": 1.60, "is_deleted": False},
            {"id": 3, "word": "Second", "start": 1.90, "end": 2.30, "is_deleted": False},
            {"id": 4, "word": "middle", "start": 2.60, "end": 3.00, "is_deleted": False},
            {"id": 5, "word": "take.", "start": 3.30, "end": 3.70, "is_deleted": False},
            {"id": 6, "word": "Third.", "start": 4.10, "end": 4.60, "is_deleted": False},
        ], [
            {"start": 0.00, "end": 0.30, "is_deleted": False},
            {"start": 0.80, "end": 1.10, "is_deleted": False},
            {"start": 1.60, "end": 1.90, "is_deleted": False},
            {"start": 2.30, "end": 2.60, "is_deleted": False},
            {"start": 3.00, "end": 3.30, "is_deleted": False},
            {"start": 3.70, "end": 4.10, "is_deleted": False},
            {"start": 4.60, "end": 5.10, "is_deleted": False},
        ])
        by_s = {round(s["start"], 2): s for s in model.silences}

        # 1. Single non-sentence word cut ([3] "Second") must NOT cascade adjacent 0.3s silences
        model.cut_words([3], True)
        self.assertFalse(by_s[1.6]["is_deleted"])
        self.assertFalse(by_s[2.3]["is_deleted"])
        model.cut_words([3], False)

        # 2. Pre-cut 2.3..2.6 manually (not via cut_words), strike Sentence 2, and restore Sentence 2:
        #    explicit silence cuts must NOT gain deleted_with_words and must remain cut after sentence restore!
        by_s[2.3]["is_deleted"] = True
        model.cut_words([3, 4, 5], True)
        self.assertFalse(by_s[1.6]["is_deleted"], "Pause after kept Sentence 1 should stay kept")
        self.assertTrue(by_s[2.3]["is_deleted"])
        self.assertFalse(by_s[2.3].get("deleted_with_words"), "Pre-cut silence must NOT gain deleted_with_words")
        self.assertTrue(by_s[3.0]["is_deleted"], "0.3s interior gap inside struck sentence must be deleted")
        self.assertTrue(by_s[3.0].get("deleted_with_words"))
        self.assertTrue(by_s[3.7]["is_deleted"], "0.4s trailing gap after struck sentence must be deleted")
        self.assertTrue(by_s[3.7].get("deleted_with_words"))

        model.cut_words([3, 4, 5], False)
        self.assertTrue(by_s[2.3]["is_deleted"], "Manually pre-cut 2.3..2.6 silence must remain cut after sentence restore")
        self.assertFalse(by_s[3.0]["is_deleted"], "3.0..3.3 interior gap should restore with sentence")
        self.assertNotIn("deleted_with_words", by_s[3.0])
        self.assertFalse(by_s[3.7]["is_deleted"], "3.7..4.1 trailing gap should restore with sentence")
        self.assertNotIn("deleted_with_words", by_s[3.7])
        by_s[2.3]["is_deleted"] = False

        # 3. Strike Sentence 2 again, switch TIGHT <-> NATURAL, and nudge kept word:
        #    deleted_with_words silences MUST survive both pacing swaps and ensure_speech_gap_silences!
        model.cut_words([3, 4, 5], True)
        apply_pacing_profile(model, "tight")
        self.assertTrue(by_s[2.3]["is_deleted"])
        self.assertTrue(by_s[3.0]["is_deleted"])
        self.assertTrue(by_s[3.7]["is_deleted"])
        apply_pacing_profile(model, "tutorial_explainer")
        self.assertTrue(by_s[2.3]["is_deleted"])
        self.assertTrue(by_s[3.0]["is_deleted"])
        self.assertTrue(by_s[3.7]["is_deleted"])

        model.nudge_word_boundary(2, "end", -1, fps=30.0)
        nudged_sil = {round(s["start"], 2): s for s in model.silences}
        self.assertTrue(nudged_sil[2.3]["is_deleted"])
        self.assertTrue(nudged_sil[3.0]["is_deleted"])
        self.assertTrue(nudged_sil[3.0].get("deleted_with_words"))
        self.assertTrue(nudged_sil[3.7]["is_deleted"])
        self.assertTrue(nudged_sil[3.7].get("deleted_with_words"))

        # 4. Restore Sentence 2 after nudging & pacing swaps -> cascades restore cleanly
        model.cut_words([3, 4, 5], False)
        restored_sil = {round(s["start"], 2): s for s in model.silences}
        self.assertFalse(restored_sil[2.3]["is_deleted"])
        self.assertFalse(restored_sil[3.0]["is_deleted"])
        self.assertNotIn("deleted_with_words", restored_sil[3.0])
        self.assertFalse(restored_sil[3.7]["is_deleted"])
        self.assertNotIn("deleted_with_words", restored_sil[3.7])

        # 5. Opening sentence strike ([1, 2]) must also remove leading intro dead air (0.0..0.3)
        model.cut_words([1, 2], True)
        after_s1 = {round(s["start"], 2): s for s in model.silences}
        self.assertTrue(after_s1[0.0]["is_deleted"], "Intro dead air before struck opening sentence must be removed")
        self.assertTrue(after_s1[0.8]["is_deleted"])
        # Note: word 2's end was nudged -1f (1.60 -> 1.567) in step 3, so sil2 starts at 1.57
        self.assertTrue(after_s1[1.57]["is_deleted"])
        model.cut_words([1, 2], False)
        self.assertFalse(after_s1[0.0]["is_deleted"])

        # 6. Standalone 1-word sentence strike ([6] "Third.") must remove trailing 0.5s dead air (4.6..5.1)
        model.cut_words([6], True)
        self.assertTrue(after_s1[4.6]["is_deleted"], "Trailing dead air after struck 1-word sentence must be removed")
        model.cut_words([6], False)
        self.assertFalse(after_s1[4.6]["is_deleted"])

        # 7. API /api/cut_words + /api/toggle_silence + save/reload round-trip
        drift_path = self.folder / "sent_api.drift"
        model.save_to_drift_file(str(drift_path))
        prev_proj, prev_file = server.CURRENT_PROJECT, server.CURRENT_DRIFT_FILE
        try:
            server.CURRENT_PROJECT = model
            server.CURRENT_DRIFT_FILE = str(drift_path)
            client = TestClient(server.app)
            resp = client.post("/api/cut_words", json={"word_ids": [3, 4, 5], "should_delete": True})
            self.assertEqual(resp.status_code, 200)
            s_map = {round(s["start"], 2): s for s in resp.json()["silences"]}
            self.assertTrue(s_map[3.0]["is_deleted"])
            self.assertTrue(s_map[3.7]["is_deleted"])
            # Find index of 3.0s silence and toggle it back manually via /api/toggle_silence
            idx_3 = next(i for i, s in enumerate(model.silences) if round(s["start"], 2) == 3.0)
            resp_tog = client.post("/api/toggle_silence", json={"index": idx_3, "should_delete": False})
            self.assertEqual(resp_tog.status_code, 200)
            self.assertFalse(model.silences[idx_3]["is_deleted"])
            self.assertNotIn("deleted_with_words", model.silences[idx_3])
            # Reload from .drift guarantees 3.7 deleted_with_words persisted while idx_3 stayed manual false
            reloaded = DriftProjectModel.load_from_drift_file(str(drift_path))
            r_map = {round(s["start"], 2): s for s in reloaded.silences}
            self.assertFalse(r_map[3.0]["is_deleted"])
            self.assertTrue(r_map[3.7]["is_deleted"])
            self.assertTrue(r_map[3.7].get("deleted_with_words"))
        finally:
            server.CURRENT_PROJECT, server.CURRENT_DRIFT_FILE = prev_proj, prev_file

        # 8. restore_all() clears all flags cleanly
        model.cut_words([3, 4, 5], True)
        model.restore_all()
        self.assertFalse(any(s.get("is_deleted") for s in model.silences))
        self.assertFalse(any(s.get("deleted_with_words") for s in model.silences))

    def test_css_hides_deleted_silences_in_kept_only_mode(self):
        css = (server.BASE_DIR / "ui" / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".hide-deleted .silence-token.deleted-silence", css)


if __name__ == "__main__":
    unittest.main()
