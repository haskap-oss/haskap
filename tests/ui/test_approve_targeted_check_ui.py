# tests/ui/test_approve_targeted_check_ui.py
# Purpose: Checks, in Chrome, that the Approve tab lists the acceptance criteria not
#   independently verified, offers Run verification first where Haskap can check one, asks for
#   the acknowledgement only for what is still not verified after it, says why a check could not
#   run and keeps offering it, and refuses the approval of a change with a failed criterion.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run is tests/review_gate/test_criterion_evidence.py's world (its `world` fixture, served
# by the real UI over the GitHub stand-in): AC4 has a reviewer's account only and words a
# check can verify (a test file holds pytest tests); AC5 ("The code is easy to read.") states
# nothing checkable. The targeted check runs the real confined pytest on the candidate.
# The targeted check's tests run in a sandboxed `harness criterion-check` child, which reads
# the UI's configuration file, as it does in use: the shared ui fixture's in-memory folders are
# written to a configuration file of their own for it (the ui fixture below).
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.github import auth
from tests.review_gate.test_criterion_evidence import (
    world,  # noqa: F401 - the run this module serves
)
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("approve-git")


# Fixture (function scope): the shared ui fixture (tests/support/github_world.py) with its
# runs, copies and archive folders in a configuration file (tests.support.standin
# .write_config) that the UI hands to the children it starts, so the criterion-check child
# finds the check it was staged in the same runs folder as the UI, as in use.
@pytest.fixture
def ui(ui, tmp_path):
    from harness.config import load_config
    from tests.support.standin import write_config

    path = write_config(tmp_path, modes=True)
    written, held = load_config(path), ui["config"]
    assert (written.runs_root, written.copy_root) == (held.runs_root, held.copy_root)
    ui["state"].config_path = path
    return ui

# The criteria the approval lists, what Run verification checks, the acknowledgement and button.
BOX = """const box = document.querySelector('[data-part=approve-exceptions]'), run = box && box.querySelector('[data-part=run-verification]');
  return {rows: box ? [...box.querySelectorAll('li[data-criterion]')].map(li => [li.dataset.criterion, li.dataset.class]) : [],
    run: run ? run.dataset.criteria : '',
    ack: (document.getElementById('ack-incomplete') || {}).parentElement ? document.getElementById('ack-incomplete').parentElement.innerText : '',
    disabled: document.getElementById('approve').disabled,
    sentence: document.querySelector('[data-part=approve-sentence]').textContent};"""


# AC4 and AC5 are listed as reviewer-supported only; Run verification checks AC4 only. With
# "I have reviewed this change" ticked, Approve stays disabled until the acknowledgement. After
# the check verifies AC4 on the candidate, only AC5 is left to acknowledge, and the
# authorization text names it.
def test_the_targeted_check_comes_first_and_only_what_it_leaves_is_accepted(ui, tmp_path):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / "chrome", 1280, 1000)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("""await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]')
          && document.getElementById('ack-incomplete'), 60000);
          document.getElementById('ack-read').click(); await new Promise(r => setTimeout(r, 300)); return 1""")
        before = page.js(BOX)
        page.js("document.querySelector('[data-part=approve-exceptions]').scrollIntoView(); return 1")
        if SHOTS.parts:
            page.shot(SHOTS / "8-criteria-before-check-desktop.png")
        page.js("""document.querySelector('[data-part=run-verification]').click();
          await until(() => document.querySelector('[data-part=approve-exceptions]')
            && !document.querySelector('[data-part=approve-exceptions] li[data-criterion=AC4]')
            && document.querySelector('[data-part=approve-sentence][data-source=server]'), 180000); return 1""", timeout=240)
        after = page.js(BOX)
        page.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
          document.getElementById('ack-incomplete').click();
          await until(() => !document.getElementById('approve').disabled, 30000); return 1""")
        enabled = page.js(BOX)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert before["rows"] == [["AC4", "reviewer_supported"], ["AC5", "reviewer_supported"]] and before["run"] == "AC4", before
    assert before["ack"] == "I understand that 2 criteria have not been independently verified." and before["disabled"], before
    assert after["rows"] == [["AC5", "reviewer_supported"]] and after["run"] == "", after
    assert after["ack"] == "I understand that 1 criterion has not been independently verified.", after
    assert "You accept AC5 as not independently verified" in enabled["sentence"] and "AC4" not in enabled["sentence"], enabled
    assert enabled["disabled"] is False


# When the targeted check's tests cannot run (the sandboxed child wrote no report), the reason
# recorded in criterion_checks.jsonl is said beside the criterion on the Approve and Review
# tabs, through the evidence API (after a reload too), and Run verification stays offered; run
# again with a working child, the check verifies the criterion and the reason is gone.
def test_a_check_that_could_not_run_says_why_and_stays_offered(ui, tmp_path):
    from tests.support.browser import Page

    state = ui["state"]
    works = state.run_criterion_tests
    state.run_criterion_tests = lambda *a, **kw: (
        None, "the check could not run in the sandbox: no space left on the device", b"")
    auth.save_token(TOKEN)
    page = Page(tmp_path / "chrome", 1280, 1000)
    note = ("[data-part=approve-exceptions] li[data-criterion=AC4] [data-part=check-not-run]")
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("""await until(() => document.querySelector('[data-part=run-verification][data-criteria=AC4]'), 60000);
          document.querySelector('[data-part=run-verification]').click(); return 1""")
        said = page.js(f"""await until(() => document.querySelector('{note}'), 60000);
          document.querySelector('[data-part=exceptions-criteria]').open = true;
          const b = document.querySelector('[data-part=run-verification][data-criteria=AC4]');
          return {{note: document.querySelector('{note}').innerText, button: !!b && !b.disabled}}""")
        if SHOTS.parts:
            page.js(f"document.querySelector('{note}').scrollIntoView({{block: 'center'}}); return 1")
            page.shot(SHOTS / "12-check-could-not-run-desktop.png")
        signin.open_signed_in(page, ui, "/#run/run-1/review")
        review = page.js("""await until(() => document.querySelector('li[data-criterion=AC4] [data-part=check-not-run]'), 60000);
          const li = document.querySelector('li[data-criterion=AC4]');
          return {note: li.querySelector('[data-part=check-not-run]').textContent,
            button: !!li.querySelector('[data-part=run-check]')}""")
        state.run_criterion_tests = works
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        page.js("""await until(() => document.querySelector('[data-part=run-verification][data-criteria=AC4]'), 60000);
          document.querySelector('[data-part=run-verification]').click();
          await until(() => document.querySelector('[data-part=approve-exceptions]')
            && !document.querySelector('[data-part=approve-exceptions] li[data-criterion=AC4]'), 180000); return 1""",
                timeout=240)
        gone = page.js("return document.querySelectorAll('[data-part=check-not-run]').length")
        assert not page.errors, page.errors
    finally:
        page.close()
    want = "The check could not run: no space left on the device."
    assert said == {"note": want, "button": True}, said
    assert review == {"note": want, "button": True}, review
    assert gone == 0


# A criterion a targeted check refuted on this candidate is shown as failed, never as missing
# evidence, and the Approve tab refuses: it says why and offers no approval (no button, no tick).
def test_a_failed_criterion_is_said_and_the_approval_is_refused(ui, world, tmp_path):  # noqa: F811
    import json

    from harness.decide import criterion_checks as cc
    from tests.support.browser import Page

    (world["run_dir"] / cc.RECORD).write_text(json.dumps({
        "criterion": "AC4", "branch": world["wt"].branch, "round": 1, "candidate_id": "candidate-a",
        "commit": world["tip"], "result": "failed",
        "evidence": {"kind": "objective", "result": "failed", "detail": "tests/test_pagekit.py holds no test"}}) + "\n")
    auth.save_token(TOKEN)
    page = Page(tmp_path / "chrome", 1280, 1000)
    try:
        signin.open_signed_in(page, ui, "/#run/run-1/approve")
        got = page.js("""await until(() => document.querySelector('[data-part=criterion-failed]'), 60000);
          await new Promise(r => setTimeout(r, 500));
          return {said: document.querySelector('[data-part=criterion-failed]').innerText,
            approve: !!document.getElementById('approve'), ticks: document.querySelectorAll('#panel-approve input[type=checkbox]').length,
            acceptance: document.querySelector('[data-part=approve-acceptance]').innerText};""")
        if SHOTS.parts:
            page.shot(SHOTS / "9-failed-criterion-refused-desktop.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["said"].startswith("AC4 failed its check: a change with a failed acceptance criterion cannot be approved."), got
    assert got["approve"] is False and got["ticks"] == 0, got
    assert "1 failed" in got["acceptance"] and "unverified" not in got["acceptance"].split("·")[0], got
