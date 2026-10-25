# tests/ui/test_approve_tests_line.py
# Purpose: Checks that the Approve tab says the tests as the final checks decided them: a CAD
#   candidate with no tests, whose criteria no test shows, reads "Tests: not applicable" with the
#   final checks' reason, never "Tests failed", and a candidate with no test command recorded reads
#   so, never "Tests passed", in a real Chrome at desktop and phone sizes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The records are simulated (written with tests/support/audit_fixture): the suite collected
# nothing and the gate's tests check passed as not applicable (harness.pipeline.
# tests_without_suite). No agent runs.

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from harness.record import events
from harness.ui import reader
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("approve-tests-line")
WHY = ("the candidate has no tests (pytest -q), and no criterion of the task is shown by tests "
       "(Haskap's CAD check, the CAD Reviewer, a measurement or Haskap's records show them)")


# Writes a finished CAD run waiting for approval whose suite collected nothing and whose gate
#   passed its tests check as not applicable. Returns: the run directory.
def _run(root: Path) -> Path:
    return af.write(
        root / "run-na", af.run_start(), af.round_start(1),
        af.build(branch="b1", candidate_id="candidate-a", tests_passed=False),
        events.CheckStarted(check="tests", ticket_id="T-1", round=1, candidate_id="candidate-a"),
        events.CheckEnded(check="tests", outcome="collected_nothing", duration_ms=300,
                          ticket_id="T-1", round=1, candidate_id="candidate-a",
                          detail="collected no tests"),
        events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                    failures=["human_approval"],
                    findings=[{"check": "required_check:tests", "passed": True,
                               "detail": "tests: not applicable — " + WHY},
                              {"check": "human_approval", "passed": False,
                               "detail": "human approval required and not recorded"}]),
        af.outcome("awaiting_approval"), af.run_end())


# The candidate's tests carry the final checks' reading, and the Approve tab and Review say it
# as they do: not applicable, with their reason; never "Tests failed".
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_tests_the_final_checks_found_not_applicable_are_not_said_failed(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "runs"
    lv = reader.live_view(_run(root))
    cand = next(c for c in lv["candidates"] if c["candidate_id"] == "candidate-a")
    assert cand["tests"]["passed"] is False and cand["tests"]["not_applicable"] == WHY, cand["tests"]

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/#run/run-na/approve", session=signin.owner_session(base))
        line = page.js("const t = await until(() => document.querySelector('[data-part=approve-tests]'), 20000);"
                       " t.scrollIntoView({block: 'center'}); return [t.dataset.state, t.innerText]")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"approve-tests-{size}-standin.png")
        page.js("document.getElementById('tab-review').click(); await new Promise(r => setTimeout(r, 600)); return 1")
        review = page.js("return document.getElementById('panel-review').innerText")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert line[0] == "not_applicable", line
    assert line[1].startswith("Tests: not applicable.") and "The candidate has no tests" in line[1], line
    assert "Tests failed" not in line[1] and "Tests failed" not in review and "Tests fail" not in review


# Writes a finished run waiting for approval whose candidate's tests are recorded as passed but
#   with no test command (no suite run of its own on the record). Returns: the run directory.
def _no_command_run(root: Path) -> Path:
    return af.write(
        root / "run-nocmd", af.run_start(), af.round_start(1),
        af.build(branch="b1", candidate_id="candidate-a", tests_passed=True),
        events.Gate(ticket_id="T-1", round=1, branch="b1", passed=False,
                    failures=["human_approval"],
                    findings=[{"check": "human_approval", "passed": False,
                               "detail": "human approval required and not recorded"}]),
        af.outcome("awaiting_approval"), af.run_end())


# With no test command recorded for the candidate, the Approve tab says so: never "Tests
# passed" beside "Test command not recorded".
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_tests_with_no_command_recorded_are_not_said_passed(tmp_path, size):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "runs"
    lv = reader.live_view(_no_command_run(root))
    cand = next(c for c in lv["candidates"] if c["candidate_id"] == "candidate-a")
    assert cand["tests"]["passed"] is True, cand["tests"]
    assert not ((cand["tests"].get("provenance") or {}).get("command")), cand["tests"]

    repo = Path(__file__).resolve().parents[2]
    config = load_config(repo / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=repo / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    w, h = {"desktop": (1280, 900), "phone": (390, 844)}[size]
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=w, height=h)
    try:
        signin.open_signed_in(page, base, "/#run/run-nocmd/approve", session=signin.owner_session(base))
        line = page.js("const t = await until(() => document.querySelector('[data-part=approve-tests]'), 20000);"
                       " t.scrollIntoView({block: 'center'}); return [t.dataset.state, t.innerText]")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.shot(SHOTS / f"approve-tests-no-command-{size}-standin.png")
        assert not page.errors, page.errors
    finally:
        page.close()
        srv.shutdown()
        srv.server_close()
    assert line == ["not_recorded", "Tests: no test command was recorded."], line
