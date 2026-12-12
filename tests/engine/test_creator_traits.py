import json
import tempfile
import unittest
from pathlib import Path

from scriptcut.engine import creator_traits as ct


def _write(tmp, data):
    p = Path(tmp) / "t.json"
    p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf8")
    return p


class CreatorTraitsTests(unittest.TestCase):
    def test_seed_file_validates(self):
        data = ct.load_traits()
        self.assertEqual(ct.validate_traits(data), [])
        ids = {t["id"] for t in data["traits"]}
        for tid in ("T01", "T02", "T05", "T06", "T07", "T08", "T11"):
            self.assertIn(tid, ids)
        approved = {t["id"] for t in data["traits"] if t["status"] == "approved"}
        # the original gap/cut seeds stay approved; later approvals (T65+ from the chat review) only add to the set
        self.assertTrue({"T01", "T02", "T05", "T06", "T07", "T08", "T11", "T01L"} <= approved)
        self.assertTrue({t["id"] for t in data["traits"] if t["status"] == "proposed"}.isdisjoint(approved))

    def test_gap_limits_default(self):
        g = ct.gap_limits()
        self.assertEqual(g["sentence_target"], 0.15)
        self.assertEqual(g["sentence_ceiling"], 0.30)
        self.assertEqual(g["word_ceiling"], 0.12)
        self.assertEqual(g["start_breather"], 0.0)

    def test_gap_limits_life_has_pivot_allowance(self):
        self.assertEqual(ct.gap_limits("life")["pivot_allowance"], 0.45)

    def test_gap_limits_builds_no_pivot(self):
        self.assertEqual(ct.gap_limits("builds")["pivot_allowance"], 0.0)

    def test_unknown_channel_like_wildcard(self):
        self.assertEqual(ct.gap_limits("nope"), ct.gap_limits(None))

    def test_proposed_excluded_by_default(self):
        res = ct.match({"channel": "builds"}, area="motion")
        self.assertTrue(all(t["status"] == "approved" for t in res))
        self.assertNotIn("T20", [t["id"] for t in res])
        res = ct.match({"channel": "builds"}, area="motion", include_proposed=True)
        self.assertTrue(any(t["id"] == "T20" for t in res))

    def test_specific_beats_general(self):
        data = {"traits": [
            {"id": "A", "area": "colour", "when": {}, "kind": "suggest", "rule": "r", "status": "approved", "params": {"c": "gold"}},
            {"id": "B", "area": "colour", "when": {"channel": "life", "sentiment": "negative"}, "kind": "suggest", "rule": "r", "status": "approved", "params": {"c": "black"}},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            p = _write(tmp, data)
            res = ct.match({"channel": "life", "sentiment": "negative"}, path=p)
            self.assertEqual([t["id"] for t in res], ["B", "A"])
            res = ct.match({"channel": "builds"}, path=p)
            self.assertEqual([t["id"] for t in res], ["A"])

    def test_missing_file_falls_back_to_builtin(self):
        g = ct.gap_limits(path=Path("Z:/does/not/exist.json"))
        self.assertEqual(g["sentence_ceiling"], 0.30)
        self.assertEqual(g["source"], "builtin")

    def test_corrupt_file_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _write(tmp, "{not json")
            g = ct.gap_limits(path=p)
            self.assertEqual(g["word_ceiling"], 0.12)
            self.assertEqual(g["source"], "builtin")

    def test_validate_rejects_bad_trait(self):
        errs = ct.validate_traits({"traits": [{"id": "X"}]})
        self.assertTrue(errs)
        self.assertTrue(ct.validate_traits({"nope": 1}))


if __name__ == "__main__":
    unittest.main()
