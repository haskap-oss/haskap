"""Contracts that keep the actual run review preview useful and read-only."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("review_fixture", ROOT / "scripts/ui_preview_run.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class ReviewFixtureTests(unittest.TestCase):

    def test_actual_render_run_required_candidate_shape_is_present(self):
        live = fixture.review_live()
        candidate = next(c for c in live["candidates"] if c["key"] == live["focus"])
        self.assertEqual(live["context"]["builders"][candidate["builder_id"]]["name"], "Builder A")
        roles = fixture.review_fixture("/api/meta")[1]["role_names"]
        self.assertTrue(all(r["role"] in roles for r in candidate["reviews"]))
        self.assertIn("3 of 3", live["evidence"]["acceptance"]["summary"])
        self.assertEqual(len(candidate["reviews"]), candidate["expected_reviews"])
        self.assertTrue(all(r["round"] == candidate["round"] for r in candidate["reviews"]))
        self.assertEqual(candidate["tests"]["provenance"]["counts"]["passed"], 18)
        self.assertEqual(live["completeness"]["total"], len(live["completeness"]["criteria"]))
        self.assertEqual({x["id"] for x in live["completeness"]["criteria"]}, {x["id"] for x in live["evidence"]["criteria"]})


    def test_fixture_records_are_independent_copies(self):
        first = fixture.review_live()
        first["candidates"][0]["reviews"].clear()
        self.assertEqual(len(fixture.review_live()["candidates"][0]["reviews"]), 2)


if __name__ == "__main__":
    unittest.main()
