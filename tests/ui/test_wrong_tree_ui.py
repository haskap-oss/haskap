# tests/ui/test_wrong_tree_ui.py
# Purpose: Checks in Chrome that the Review tab of a loop run whose final verdict was
#   made on the wrong tree sets those reviews aside as a Haskap defect.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The records are stand-ins written by tests/loops/test_loop_wrong_tree_resume.py and
# served by the real UI server, signed in.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("wrong-tree-ui")

# A signed-in UI server on a scratch port over the stand-in wrong-tree run (run-w1),
# with the run treated as a current, unrestricted record.
# Yields: base, session, judged (the judged candidates) and key (the judged candidate's
# Review key, r<round>:<candidate id>); stops the server afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import reader, server
    from tests.loops import test_loop_wrong_tree_resume as wt

    _repo, _out, old, judged = wt._old_build(tmp_path / "a")
    key = wt.built(old, judged)
    monkeypatch.setattr(reader, "record_restriction", lambda _d: None)
    monkeypatch.setattr(reader, "historical_reason", lambda _d: "")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(
        update={"runs_root": old.dir.parent})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base), "judged": judged, "key": key}
    finally:
        srv.shutdown()
        srv.server_close()


# The Review tab lists the two wrong-tree reviews as one skipped "Set aside" line naming
# each reviewer and the Haskap defect, with no review rows and no "reviews missing" row.
def test_the_review_tab_marks_the_wrong_tree_reviews_invalid(served, tmp_path):
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1100)
    try:
        signin.open_signed_in(page, served["base"], "/#run/run-w1", session=served["session"])
        page.js("location.hash = '#run/run-w1/review'; return 1")
        # Review: reviews of the wrong tree are one "Set aside" line, never reviews of the change.
        got = page.js("""
          const aside = await until(() => document.querySelector('#panel-review [data-part=review-set-aside]'), 20000);
          aside.scrollIntoView({block: 'center'});
          return {aside: aside.textContent, state: aside.dataset.state,
                  checks: [...document.querySelectorAll('#panel-review [data-part=review-check]')].map(x => x.textContent),
                  missing: !!document.querySelector('#panel-review [data-key=reviews-missing]')};
        """)
        if SHOTS.name:
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / "review-invalid-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["checks"] == [] and not got["missing"] and got["state"] == "skipped", got
    assert got["aside"].startswith("Set aside: 2 reviews"), got["aside"]
    for who in ("Architecture reviewer", "Security reviewer"):
        assert who + ": examined the wrong tree: a Haskap defect" in got["aside"], got["aside"]
    assert "Not counted as reviews of this change." in got["aside"], got["aside"]
