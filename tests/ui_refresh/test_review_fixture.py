"""Contracts that keep the actual run review preview useful and read-only."""
from pathlib import Path
import importlib.util
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("review_fixture", ROOT / "scripts/ui_preview_run.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class ReviewFixtureTests(unittest.TestCase):
    def test_sidebar_and_review_route_refer_to_the_same_run(self):
        run = fixture.review_runs()["runs"][0]
        self.assertEqual(fixture.REVIEW_ROUTE, "#run/" + run["run_id"] + "/review")
        self.assertEqual(fixture.review_fixture("/api/run/" + run["run_id"] + "/live")[0], 200)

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

    def test_historical_preview_has_no_approval_subject_or_executable_checks(self):
        live = fixture.review_live()
        # Mirrors the real frontend's publishable prerequisite (runState).
        publishable = live["outcome"]["status"] in {"awaiting_approval", "ready_for_pr"} and live["phase"]["phase"] != "record"
        self.assertFalse(publishable)
        self.assertNotIn(live["eligibility"]["state"], {"eligible", "no_destination"})
        self.assertFalse(live["running"])
        self.assertTrue(all(x["check_available"] is False for x in live["evidence"]["criteria"]))
        self.assertIsNone(fixture.review_fixture("/api/run/preview/git/authorize"))

    def test_fixture_records_are_independent_copies(self):
        first = fixture.review_live()
        first["candidates"][0]["reviews"].clear()
        self.assertEqual(len(fixture.review_live()["candidates"][0]["reviews"]), 2)


if __name__ == "__main__":
    unittest.main()
