# tests/ui/test_selector_fix_ui.py
# Purpose: Checks the run page header, in Chrome, for a loop whose final checks refused
#   the confirmed version.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The header says "Final checks failed", names the failed check, and says the best
# version was kept, as a live run showed it. The records are stand-ins written by the
# loop engine (tests/loops/test_loop_final_checks.py) and served by the real UI server,
# signed in.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("selector-fix-ui")

READ_HEADER = """
  await until(() => document.querySelector('[data-part=run-headline]'), 20000);
  await until(() => [...document.querySelectorAll('[data-part=run-summary] p.why')].length, 20000);
  const box = document.querySelector('[data-part=run-summary]');
  return {head: document.querySelector('[data-part=run-headline]').textContent,
          why: [...box.querySelectorAll('p.why')].map(p => p.textContent),
          actions: [...document.querySelectorAll('[data-part=run-actions] button')].map(b => b.textContent),
          text: box.textContent};
"""


# A UI server in this process on a scratch port over one loop run whose final checks
# failed on browser acceptance, with the record restriction checks bypassed and a
# signed-in session; shuts the server down afterwards.
@pytest.fixture
def served(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import reader, server
    from tests.loops import test_loop_final_checks as fc
    _out2, ended, _ag, _jd = fc._run(tmp_path / "b", {
        "gate_passed": False, "gate_failures": ["required_check:browser_acceptance", "human_approval"],
        "blocking": [fc.BROWSER]}, run_id="run-f1")
    root = tmp_path / "runs"
    shutil.copytree(ended.dir, root / "run-f1")
    # The stand-in run is read as a whole record of this version the page can act on,
    # not as history or a restricted record.
    monkeypatch.setattr(reader, "record_restriction", lambda _d: None)
    monkeypatch.setattr(reader, "historical_reason", lambda _d: "")
    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "session": signin.owner_session(base)}
    finally:
        srv.shutdown()
        srv.server_close()


# Opens the run's page in Chrome at 1280x900, reads its header and saves screenshot
# `shot` when HASKAP_TEST_SHOTS is set.
# Returns: the READ_HEADER result (headline, why lines, action buttons, header text).
# Errors: AssertionError when the page logged an error.
def _header(served, tmp_path, run_id: str, shot: str) -> dict:
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=900)
    try:
        signin.open_signed_in(page, served["base"], f"/#run/{run_id}", session=served["session"])
        got = page.js(READ_HEADER)
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            page.shot(SHOTS / shot)
        assert not page.errors, page.errors
        return got
    finally:
        page.close()


# The header ends "Final checks failed", names browser acceptance with its failed
# assertions, says the best version was kept, and never says "outside".
def test_the_header_of_a_loop_refused_by_its_final_checks_names_them(served, tmp_path):
    got = _header(served, tmp_path, "run-f1", "header-final-checks-standin.png")
    assert got["head"].endswith("Final checks failed"), got
    assert "outside" not in got["text"], got
    assert any("browser acceptance (2 of 26 assertions failed)" in w for w in got["why"]), got
    assert any("Best version kept" in w for w in got["why"]), got
