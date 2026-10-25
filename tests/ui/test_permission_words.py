# tests/ui/test_permission_words.py
# Purpose: Checks that three permissions are each said as themselves: more model
#   requests, more execution scope and the final candidate.
# Used by: pytest (scripts/run_tests.py collects it).
#
# More model requests: a run paused at its request limit offers "Approve the larger
# budget"; its header, its sentence, its Activity ending and its Review say budget and
# model requests, never "resume".
# More execution scope: a run paused before a call outside its approved resume plan
# offers "Approve the larger resume"; none of it says budget.
# The final candidate: "Approve and open draft PR" on a run that passed, with no pause
# control beside it.
# No pause says "waiting for your approval", the candidate's words, and neither pause
# offers the candidate's Approve.
# Simulated: stand-in runs (tests/support/resume_chain_world.py, and the GitHub stand-in
# world for the candidate), the real UI server and, for the page, real headless Chrome.

from __future__ import annotations

import time

import pytest

from harness.ui import pause_words, reader
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui import test_request_budget_ui as budget_ui

SIZES, _open = budget_ui.SIZES, budget_ui._open
served = budget_ui.served  # the fixture: the request-budget page's stand-in runs, paused at the limit and outside the plan

LIMIT, OUTSIDE = "run-limit", "run-paused"
SHOTS = shots_folder("permission-words")
CANDIDATE_WORDS = "waiting for your approval"


# Returns the live view's phase for the stand-in run `run`.
def _phase(served, run: str) -> dict:
    return reader.live_view(served["runs"] / run)["phase"]


# The live view and the Activity ending word the request-limit pause as a larger budget
# and the out-of-plan pause as a larger resume; neither uses the candidate's approval
# words.
def test_the_server_says_each_pause_as_its_own_permission(served):
    lim, out = _phase(served, LIMIT), _phase(served, OUTSIDE)
    assert lim["label"] == "Paused at its request limit", lim
    assert out["label"] == "Paused before work outside its approved plan", out
    # Requests: the budget and its model requests, never a resume.
    for said in (lim["next"], lim["review"]):
        assert "Approve the larger budget" in said and "model requests" in said, said
        assert "resume" not in said.lower(), said
    # Execution scope: the call outside the plan, never a budget.
    for said in (out["next"], out["review"]):
        assert "Approve the larger resume" in said and "budget" not in said.lower(), said
    # Neither is the candidate's approval.
    for ph in (lim, out):
        assert CANDIDATE_WORDS not in (ph["label"] + ph["next"] + ph["review"]).lower(), ph
        assert "nothing to approve here yet" in ph["review"], ph
    assert reader.STATUS_LABEL["paused_scope"] != reader.STATUS_LABEL["awaiting_approval"]
    assert CANDIDATE_WORDS not in reader.STATUS_LABEL["paused_scope"].lower()
    # The Activity ending, by the same cause.
    lim_end = pause_words.ending("paused_scope", [{"event": "request_limit_paused",
                                                   "reason": "limit"}])
    out_end = pause_words.ending("paused_scope", [{"event": "request_limit_paused",
                                                   "reason": "outside"}])
    assert "larger budget" in lim_end and "resume" not in lim_end, lim_end
    assert "larger resume" in out_end and "budget" not in out_end, out_end
    # Any other run's phase is left as it was.
    ph = {"phase": "blocked", "next": "x"}
    assert pause_words.scope_phase(ph, "escalated_gate", [{"event": "request_limit_paused",
                                                           "reason": "limit"}]) is ph


# Returns the run page's headline, the larger-approval button's label, the text of the
# row after that button's row, what approving allows ("If you approve" or "More
# requests") and whether the candidate's #approve button exists.
def _read(page) -> dict:
    return page.js("""const q = s => document.querySelector(s), t = s => (q(s) || {}).innerText || '';
      const b = q('[data-part=resume-approve-larger]'), row = b && b.parentElement;
      return {headline: t('[data-part=run-headline]'), approve: b ? b.innerText : '',
        after: row && row.nextElementSibling ? row.nextElementSibling.innerText : '',
        extra: t('[data-part=resume-scope-extra]'), candidate_approve: !!q('#approve')}""")


# Opens the Review tab, waits up to 20 s for its panel to show text, and returns that
# text.
def _review(page) -> str:
    return page.js("document.getElementById('tab-review').click();"
                   " await until(() => !document.getElementById('panel-review').hidden"
                   " && document.getElementById('panel-review').innerText.trim(), 20000);"
                   " return document.getElementById('panel-review').innerText")


# In Chrome at desktop size, each paused run's headline, approval button and Review name
# its own permission and offer no candidate Approve.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.parametrize("size", ["desktop"])
def test_the_page_names_each_pause_by_its_own_permission(served, tmp_path, size):
    w, h = SIZES[size]
    shown = {}
    page = Page(tmp_path / f"chrome-{size}-{time.monotonic_ns()}", width=w, height=h)
    try:
        for run in (LIMIT, OUTSIDE):
            _open(page, served, run, "resume-approve-larger")
            shown[run] = {**_read(page), "review": _review(page)}
        assert page.errors == [], page.errors
    finally:
        page.close()
    lim, out = shown[LIMIT], shown[OUTSIDE]
    assert lim["headline"] == "Paused at its request limit", lim
    assert lim["approve"] == "Approve the larger budget", lim
    assert "more requests for the resume" in lim["extra"], lim
    assert lim["after"] == "Nothing more is sent until you approve. Finished work is reused.", lim
    assert out["headline"] == "Paused before work outside its approved plan", out
    assert out["approve"] == "Approve the larger resume", out
    assert "budget" not in out["after"].lower(), out
    # Review offers neither pause's control nor the candidate's Approve
    # (these runs have no candidate; a paused run's candidate's Review is
    # tests/journeys/test_approval_ready_path.py's).
    assert "budget" not in out["review"].lower(), out
    for s in (lim, out):
        assert not s["candidate_approve"], s
        assert CANDIDATE_WORDS not in s["headline"].lower(), s
        assert "below" not in s["review"] and "Approve" not in s["review"], s


# In Chrome, a passed run's Approve tab offers "Approve and open draft PR" with no
# pause control or pause words; screenshot when HASKAP_TEST_SHOTS is set.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_candidates_approval_is_its_own_and_offers_no_pause_control(ui, tmp_path):
    from harness.github import auth
    from tests.support.github_world import TOKEN

    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1440, height=900)
    try:
        signin.open_signed_in(page, ui["base"], "/#run/run-1/approve", session=ui["session"])
        page.js("await until(() => document.getElementById('approve'), 30000); return 1")
        shown = page.js("""const q = s => document.querySelector(s);
          return {approve: q('#approve').innerText, headline: q('[data-part=run-headline]').innerText,
            pause: !!q('[data-part=resume-approve-larger]'), text: document.body.innerText,
            binding: (q('[data-part=approve-decision] [data-part=technical-details] [data-part=approve-binding]') || {}).textContent || ''}""")
        if SHOTS.name:
            SHOTS.mkdir(parents=True, exist_ok=True)
            page.js("document.getElementById('approve').scrollIntoView({block: 'center'}); return 1")
            time.sleep(0.6)
            page.shot(SHOTS / "final-approval-desktop-standin.png")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert shown["approve"] == "Approve and open draft PR", shown["approve"]
    # The approval is of this candidate's exact commit and texts: said in Final approval's
    # Technical details.
    assert shown["binding"] == ("Approving authorises exactly this commit and these texts. If any of them "
                                "changes, Haskap refuses the approval."), shown["binding"]
    assert not shown["pause"] and "Paused" not in shown["headline"], shown["headline"]
    for word in ("Approve the larger budget", "Approve the larger resume"):
        assert word not in shown["text"], word
