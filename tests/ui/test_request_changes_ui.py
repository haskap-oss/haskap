# tests/ui/test_request_changes_ui.py
# Purpose: Checks in Chrome the Approve tab's decision that is not an approval, Request changes
#   (feedback recorded, the revision's state shown, never a Git publishing step), a rejection
#   recorded through the server's route (kept for compatibility; the tab offers none) that sends
#   nothing to GitHub, a stale tab refused in the server's words, one request for a repeated or
#   resent submission, and a revised candidate that only its own run offers for a fresh
#   approval, with the Review tab's comparison and the Help entries.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed
# in, GitHub stood in). Decisions go through the real routes and stages
# (harness.github.stages.request_changes, and reject through its route). The revision engine itself is stood in
# (UIState.start_revision and revision_view, _Revisions below): it counts the revisions started
# and reports a phase the test sets; no model is asked anything. The revised-candidate test
# builds a second run of the lineage as a revision run records itself (revision_started, its
# own build of the reviewed commit) and reads it with the real revision_view.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1440x900, phone 390x844).

from __future__ import annotations

import subprocess

import pytest

from harness.github import auth
from harness.github import publish as pub
from harness.github.record import read_publication
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN, git, post, reviewed
from tests.support.shots import shots_folder
from tests.ui.test_approve_git_ui import READY, _capture

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("request-changes")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
RUN = "run-1"
FEEDBACK = "Keep total() returning the plain sum.\nAlso add a test for an empty list:\ntotal([]) must be 0."
# Words that belong to a Git publication only: never shown while changes are requested.
PUBLISHING = ("Opening the draft pull request", "Pushing the branch", "Starting the approved operation")


# Stands in for the revision engine (UIState.start_revision and revision_view): each start is
# counted, and the view reports `phase` for the last request started.
class _Revisions:
    # No revision started yet; the phase a started one reports.
    def __init__(self, phase="planning"):
        self.started: list[dict] = []
        self.phase = phase

    # Counts the start and answers as the engine does when its planning turn starts.
    def start(self, run_id, record, body=None):
        self.started.append(dict(record))
        return {"started": True, "phase": "planning", "revision": record.get("revision"),
                "session_id": "conv-standin"}

    # The revision view of the last request started, or None before one.
    def view(self, run_id):
        if not self.started:
            return None
        r = self.started[-1]
        failed = self.phase == "failed"
        return {"revision": r.get("revision"), "phase": self.phase, "feedback": r.get("feedback"),
                "request_id": r.get("request_id"), "session_id": "conv-standin", "plan": None,
                "child_run_id": "", "candidate_id": "", "candidate_commit": "",
                "candidate_tree": "",
                "error": "the Task Planner's turn ended without a plan" if failed else "",
                "recovery": "Try again to ask the Task Planner again." if failed else "",
                "can_retry": failed,
                "budget": None, "of": None,
                "words": {"planning": "Changes requested. Haskap is revising the candidate: the "
                                      "Task Planner is planning the changes.",
                          "revising": "Changes requested. Haskap is revising the candidate "
                                      f"(Revision {int(r.get('revision')) - 1}).",
                          "failed": f"Revision {int(r.get('revision')) - 1} did not finish. The Task "
                                    "Planner's turn ended without a plan."}.get(self.phase, "")}


# Puts the revision stand-in on the UI's state. Returns it.
def _revisions(ui, phase="planning"):
    rv = _Revisions(phase)
    ui["state"].start_revision = rv.start
    ui["state"].revision_view = rv.view
    return rv


# Opens a signed-in Chrome page at size on run_id's tab, waiting for ready (JS returning truthy).
# Returns: the Page.
def _open(ui, tmp_path, size="desktop", run_id=RUN, tab="approve", ready=READY):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{size}-{run_id}", *SIZES[size])
    signin.open_signed_in(page, ui, f"/#run/{run_id}/{tab}")
    page.js(ready)
    return page


# Saves a viewport screenshot named name at size, after scrolling selector to the top, when
# screenshots are wanted.
def _shot(page, name, size, selector=None):
    if not SHOTS.parts:
        return
    page.size(*SIZES[size])
    if selector:
        page.js(f"const e = document.querySelector({selector!r}); if (e) e.scrollIntoView({{block: 'start'}});"
                " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
    page.shot(SHOTS / f"{name}-{size}.png")


# The run's publication records of event ev.
def _records(ev, run_id=RUN):
    return [r for r in read_publication(run_id) if r.get("event") == ev]


# Every call to the stand-in GitHub that would change something there.
def _mutations(fake):
    return [c for c in fake.calls if c[0] in ("POST", "PUT", "PATCH", "DELETE")]


# The Approve tab's decision state for a test.
DECIDE = """const q = s => document.querySelector(s);
  return {approve: q('#approve') ? q('#approve').textContent : null, rc: q('#request-changes') ? q('#request-changes').textContent : null,
    rj: q('#reject-stop') ? q('#reject-stop').textContent : null, decline: !!q('#decline'),
    panel: (q('[data-part=request-changes]') || {}).innerText || '',
    submit: q('#rc-submit') ? q('#rc-submit').disabled : null,
    head: (q('[data-part=run-headline]') || {}).innerText || '', text: document.body.innerText,
    overflow: document.documentElement.scrollWidth > innerWidth + 1};"""


# Request changes: beside Approve there is Request changes (no Decline, no Reject and stop); the
# panel says what to describe and keeps Submit changes disabled while the text is blank; a
# double press submits once. The feedback reaches the run's publication record verbatim (one
# change request, one revision started), the header says "Changes requested" (once on the run
# page), the tab "Haskap is revising the candidate." with the feedback quoted and the step; nothing
# anywhere says a Git publication step. Nothing is sent to GitHub. When the revision moves on
# to building, the stage indicator and the header follow.
@pytest.mark.parametrize("size", list(SIZES))
def test_request_changes_records_the_feedback_and_shows_the_revision(ui, tmp_path, size):
    fake, bare = ui["fake"], ui["world"]["bare"]
    refs = git(bare, "for-each-ref", "--format=%(refname) %(objectname)")
    rv = _revisions(ui)
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        before = page.js(DECIDE)
        _shot(page, "1-three-actions", size, "[data-part=approve-decision]")
        page.js("""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = '   \\n  '; t.dispatchEvent(new Event('input'));
          document.getElementById('rc-submit').click(); await new Promise(r => setTimeout(r, 400)); return 1""")
        blank = page.js(DECIDE)
        recorded_blank = _records("changes_requested")
        page.js(f"""const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input')); return 1""")
        filled = page.js(DECIDE)
        _shot(page, "2-request-panel-filled", size, "[data-part=request-changes]")
        # Pressed twice at once: one submission.
        page.js("""const b = document.getElementById('rc-submit'); b.click(); b.click();
          await until(() => document.querySelector('[data-part=revision-state] [data-part=revision-said]'), 30000); return 1""")
        after = page.js("""await until(() => /Changes requested|Revising/.test((document.querySelector('[data-part=run-headline]') || {}).innerText || ''), 30000);
          const q = s => document.querySelector(s);
          return {said: q('[data-part=revision-said]').innerText, quote: q('[data-part=revision-feedback]').innerText,
            phase: q('[data-part=revision-state]').dataset.phase, now: (q('[data-part=revision-state] [data-part=action-progress]') || {dataset: {}}).dataset.current || '',
            head: q('[data-part=run-headline]').innerText, approve: !!q('#approve'), text: document.body.innerText,
            card: q('[data-part=approve-review]').innerText, thread: q('#thread').innerText,
            overflow: document.documentElement.scrollWidth > innerWidth + 1}""")
        # The sidebar follows the answer at once, with no reload of the page.
        now_side = page.js("""await until(() => /Changes requested/.test((document.querySelector('[data-part=side-row][href="#run/run-1"]') || {}).innerText || ''), 15000);
          return {text: document.querySelector('[data-part=side-row][href="#run/run-1"]').innerText,
            waiting: !!document.querySelector('#jobs [data-part=waiting] a.conv[data-id="run-1"]')}""")
        _shot(page, "3-changes-requested-revising", size, "[data-part=approve-candidate]")
        rv.phase = "revising"
        page.js("lastLiveKey = ''; await renderRun(view.id); return 1")
        moved = page.js("""await until(() => (document.querySelector('[data-part=revision-state]') || {dataset: {}}).dataset.phase === 'revising'
            && /Revising \\(Revision 1\\)/.test(document.querySelector('[data-part=run-headline]').innerText), 30000);
          await until(() => (document.querySelector('[data-part=revision-state] [data-part=action-progress]') || {dataset: {}}).dataset.current === 'revising', 30000);
          return {now: document.querySelector('[data-part=revision-state] [data-part=action-progress]').dataset.current,
            head: document.querySelector('[data-part=run-headline]').innerText, text: document.body.innerText}""")
        # The sidebar says the decision too, and the run no longer waits for you.
        side = page.js("""await loadSidebar(); await until(() => document.querySelector('[data-part=side-row][href="#run/run-1"]'), 15000);
          const r = document.querySelector('[data-part=side-row][href="#run/run-1"]'); return {text: r.innerText, waiting: !!document.querySelector('#jobs [data-part=waiting] a.conv[data-id="run-1"]'), needs: runItem(sidebarData.runs.find(x => x.run_id === 'run-1')).needs}""")
        activity = page.js("""selectTab('activity'); await until(() => document.querySelector('[data-part=activity-feedback]'), 30000);
          return document.querySelector('[data-part=activity-feedback]').closest('li').innerText""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert before["approve"] and before["rc"] == "Request changes" and before["rj"] is None, before
    assert not before["decline"] and not before["overflow"], before
    assert "Describe what you want changed before this candidate can be approved." in blank["panel"], blank
    assert blank["submit"] is True and recorded_blank == [], (blank, recorded_blank)
    assert filled["submit"] is False, filled
    [rec] = _records("changes_requested")
    assert rec["feedback"] == FEEDBACK and rec["candidate_commit"] == ui["world"]["tip"], rec
    assert [r["request_id"] for r in rv.started] == [rec["request_id"]]
    assert after["said"] == "Haskap is revising the candidate.", after
    assert after["quote"] == FEEDBACK and after["phase"] == "planning" and after["now"] == "planning", after
    assert after["head"].startswith("Changes requested") and not after["approve"] and not after["overflow"], after
    # Said once, by the header: the candidate card says what the review found, never "Ready".
    assert after["card"].startswith("Review") and "Ready" not in after["card"], after
    assert after["thread"].count("Changes requested") == 1, after["thread"]
    assert "Ready for review" not in now_side["text"] and not now_side["waiting"], now_side
    assert moved["now"] == "revising" and "Revising (Revision 1)" in moved["head"], moved
    for t in (after["text"], moved["text"]):
        assert not any(w in t for w in PUBLISHING), t
    # The sidebar's short word: run-1 has no conversation, so its revision is "a later run".
    assert ("Changes requested" in side["text"] or "Revised in a later run" in side["text"]) and "Ready for review" not in side["text"], side
    assert side["needs"] is False and not side["waiting"], side
    assert "Changes requested" in activity and "Keep total() returning the plain sum." in activity, activity
    assert spawned == [] and fake.pulls == [] and _mutations(fake) == [], fake.calls
    assert git(bare, "for-each-ref", "--format=%(refname) %(objectname)") == refs


# A submission whose answer was lost (the request reached the server, the page saw a network
# failure) is sent again with the same request id when pressed again: one change request is
# recorded and one revision started; the page then shows the revision.
def test_a_resent_request_changes_is_one_request(ui, tmp_path):
    rv = _revisions(ui)
    page = _open(ui, tmp_path)
    try:
        page.js(f"""// The first request reaches the server; its answer is lost.
          const real = window.fetch; window.sentIds = [];
          window.fetch = async (url, o) => {{ if (String(url).endsWith('/git/request-changes')) {{
              window.sentIds.push(JSON.parse(o.body).request_id);
              if (window.sentIds.length === 1) {{ await real(url, o); throw new TypeError('Failed to fetch'); }} }}
            return real(url, o); }};
          document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input'));
          document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=rc-result] [data-part=error-box]'), 30000); return 1""")
        lost = page.js("""return {said: document.querySelector('[data-part=rc-result]').innerText,
          kept: document.getElementById('rc-feedback').value}""")
        page.js("""document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=revision-state]'), 30000); return 1""")
        ids = page.js("return window.sentIds")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "was not sent" in lost["said"] and lost["kept"] == FEEDBACK, lost
    assert len(ids) == 2 and ids[0] == ids[1], ids
    [rec] = _records("changes_requested")
    assert rec["request_id"] == ids[0]
    assert len(rv.started) == 1


# A revision that did not finish reopens the candidate: the Approve tab shows the revision's
# failure words (with Try again) above the actions again, Approve and Request changes (no Reject
# and stop), and nothing says "Changes requested" any more.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_failed_revision_offers_the_candidate_again(ui, tmp_path, size):
    rv = _revisions(ui)
    page = _open(ui, tmp_path, size)
    try:
        page.js(f"""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input'));
          document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=revision-state]'), 30000); return 1""")
        rv.phase = "failed"
        got = page.js("""lastLiveKey = ''; await renderRun(view.id);
          await until(() => document.querySelector('[data-part=revision-state][data-reopened=true][data-phase=failed]') && document.getElementById('approve'), 60000);
          const q = s => document.querySelector(s), sec = q('[data-part=revision-state]');
          return {said: q('[data-part=revision-said]').innerText, err: (q('[data-part=revision-error]') || q('[data-part=revision-state] [data-part=progress-words]') || {}).innerText || '',
            retry: !!q('#revision-retry'), reopened: (q('[data-part=revision-reopened]') || {}).innerText || '',
            above: !!(sec.compareDocumentPosition(q('#approve')) & Node.DOCUMENT_POSITION_FOLLOWING),
            buttons: [q('#approve'), q('#request-changes'), q('#reject-stop')].map(b => b ? b.textContent : null),
            card: q('[data-part=approve-review]').innerText, head: q('[data-part=run-headline]').innerText}""")
        # The run list (the sidebar's rows, UIState.reconcile) reads the revision's progress as
        # the run page does.
        row = page.js("""const r = await api('/api/runs');
          const x = r.runs.find(x => x.run_id === view.id);
          return ((x.publication || {}).approval || {}).state || ''""")
        _shot(page, "9-revision-failed-candidate-offered-again", size, "[data-part=revision-state]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["said"] == "The revision did not finish.", got
    assert "ended without a plan" in got["err"] and got["retry"] and got["above"], got
    assert "approve this candidate as it is" in got["reopened"], got
    assert got["buttons"][0].startswith("Approve") and got["buttons"][1:] == ["Request changes", None], got
    assert not got["card"].startswith("Changes requested"), got
    assert row == "awaiting_approval", row
    assert len(rv.started) == 1


# A stale tab cannot decide: after another tab declined for now (the record moved on), Submit
# changes is refused in the server's words with its recovery and the text kept; nothing is
# recorded. A tab that shows another candidate than the run's is refused as well. Read the
# candidate again draws the run as it is, and the same text then submits.
def test_a_stale_tab_is_refused_with_the_servers_words(ui, tmp_path):
    rv = _revisions(ui)
    page = _open(ui, tmp_path)
    try:
        page.js(f"""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input')); return 1""")
        # Another tab: "not now" on the pull request, which changes the decision record.
        status, said = post(ui, f"/api/run/{RUN}/git/decline", {"operation": "open_pr"})
        assert status == 200 and said.get("declined") is True, said
        stale = page.js("""document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=rc-result] [data-part=error-box]'), 30000);
          const e = document.querySelector('[data-part=rc-result] [data-part=error-box]');
          return {kind: e.dataset.kind, said: e.innerText, kept: document.getElementById('rc-feedback').value,
            reload: !!document.querySelector('[data-part=decision-reload]')}""")
        recorded_stale = _records("changes_requested")
        # A tab that shows another candidate (its commit is not the run's).
        other = page.js("""const real = window.fetch;
          window.fetch = (url, o) => { if (String(url).endsWith('/git/request-changes')) { const b = JSON.parse(o.body);
              b.candidate_commit = 'f'.repeat(40); delete b.seen_seq; o = {...o, body: JSON.stringify(b)}; window.fetch = real; }
            return real(url, o); };
          document.getElementById('rc-submit').click();
          await until(() => (document.querySelector('[data-part=rc-result] [data-part=error-box]') || {dataset: {}}).dataset.kind === 'candidate_changed', 30000);
          return document.querySelector('[data-part=rc-result]').innerText""")
        recorded_other = _records("changes_requested")
        page.js("""document.querySelector('[data-part=decision-reload]').click();
          await until(() => document.getElementById('request-changes'), 30000);
          await until(() => document.getElementById('rc-feedback') || (document.getElementById('request-changes').click(), false), 30000);
          return 1""")
        kept = page.js("return document.getElementById('rc-feedback').value")
        page.js("""document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=revision-state]'), 30000); return 1""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert stale["kind"] == "stale_view" and "changed since this page read it" in stale["said"], stale
    assert "reload the run" in stale["said"].lower() and stale["kept"] == FEEDBACK and stale["reload"], stale
    assert "candidate is" in other and "another candidate" in other, other
    assert recorded_stale == [] and recorded_other == []
    assert kept == FEEDBACK
    [rec] = _records("changes_requested")
    assert rec["feedback"] == FEEDBACK and len(rv.started) == 1


# An older rejection in a run's record (the tab offers no Reject and stop) still reads: the tab
# shows one quiet line with its reason, the header says it, and no Git action is left. Nothing
# was published for it, so GitHub's refs are unchanged.
@pytest.mark.parametrize("size", list(SIZES))
def test_an_older_rejection_in_the_record_still_reads(ui, tmp_path, size):
    fake, bare = ui["fake"], ui["world"]["bare"]
    refs = git(bare, "for-each-ref", "--format=%(refname) %(objectname)")
    rv = _revisions(ui)
    spawned = _capture(ui)
    page = _open(ui, tmp_path, size)
    try:
        offered = page.js("return !!document.getElementById('reject-stop')")
        tree = git(ui["world"]["copy"], "rev-parse", f"{ui['world']['tip']}^{{tree}}")
        pub._append(RUN, {"event": "rejected", "candidate_id": "candidate-a",
                          "candidate_commit": ui["world"]["tip"], "candidate_tree": tree,
                          "reason": "Not needed any more.", "request_id": "rj-route-1"})
        done = page.js("""lastLiveKey = ''; await renderRun(view.id);
          await until(() => document.querySelector('[data-part=rejected-line]'), 30000);
          await until(() => /Rejected/.test(document.querySelector('[data-part=run-headline]').innerText), 30000);
          return {line: document.querySelector('[data-part=rejected-line]').innerText, reason: document.querySelector('[data-part=rejected-reason]').innerText,
            head: document.querySelector('[data-part=run-headline]').innerText, approve: !!document.getElementById('approve'),
            rc: !!document.getElementById('request-changes'), text: document.body.innerText}""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert offered is False, offered
    assert "Nothing was published" in done["line"] and done["reason"] == "Not needed any more.", done
    assert done["head"].startswith("Rejected") and not done["approve"] and not done["rc"], done
    assert not any(w in done["text"] for w in PUBLISHING), done["text"]
    [rec] = _records("rejected")
    assert rec["reason"] == "Not needed any more." and _records("changes_requested") == []
    assert rv.started == [] and spawned == [] and fake.pulls == [] and _mutations(fake) == [], fake.calls
    assert git(bare, "for-each-ref", "--format=%(refname) %(objectname)") == refs


# Builds run-2, a revision of run-1's candidate as a revision run records itself (request:
# run-1's change request is recorded here; else it is already recorded): run_start
# resuming run-1, revision_started (revision 2, the feedback, run-1's candidate as baseline),
# its baseline checked, a build on a branch made from that commit (an empty-list test added),
# the review of its commit, the gate awaiting approval, its integrity validated. Run-1's
# records say the same: its change request and the revision run it started (publication
# journal), and the revision's request and start (revision journal).
# Returns: the revised tip.
def _revision_run(ui, *, request=True):
    from harness.github import stages
    from harness.github.publish import Locations
    from harness.record import revision

    w = ui["world"]
    copy, tip = w["copy"], w["tip"]
    tree = git(copy, "rev-parse", f"{tip}^{{tree}}")
    r1 = w["run_dir"]
    where = Locations.of(ui["config"], tickets_root=ui["state"].tickets_root)
    out = stages.request_changes(r1, {"candidate_id": "candidate-a", "candidate_commit": tip,
                                      "candidate_tree": tree, "feedback": FEEDBACK,
                                      "request_id": "rc-world-1"}, where=where) if request \
        else {"ok": True}
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-2/def7654321", base_ref=tip)
    git(wt.path, "config", "user.email", "t@t"); git(wt.path, "config", "user.name", "t")
    (wt.path / "tests").mkdir(exist_ok=True)
    (wt.path / "tests" / "test_total.py").write_text(
        "from src.app import total\n\n\ndef test_empty():\n    assert total([]) == 0\n")
    commit_all(worktree=wt, message="revision 2")
    tip2 = git(copy, "rev-parse", wt.branch)
    base = {"candidate_id": "candidate-a", "branch": "harness/run-1/abc1234567", "commit": tip,
            "tree": tree, "base": w["base_sha"]}
    r2 = r1.parent / "run-2"
    af.write(r2, af.run_start(objective="fix total", resumed_from="run-1"),
             events.RevisionStarted(parent_run_id="run-1", revision=2,
                                    request_id=_records("changes_requested")[-1]["request_id"],
                                    feedback=FEEDBACK, baseline=base),
             events.RevisionBaseline(revision=2, candidate_id="candidate-a",
                                     branch=base["branch"], commit=tip, tree=tree,
                                     base=w["base_sha"], verified=True, detail="checked"),
             events.WorkingCopy(path=str(copy), origin=str(w["clone"]), base_sha=w["base_sha"],
                                reused=True),
             events.Plan(tickets=[{"id": "T-1", "problem": "total() adds one",
                                   "definition_of_done": "total([1,2]) == 3"}], ticket_path=""),
             af.build(branch=wt.branch, candidate_id="candidate-b", files=["tests/test_total.py"],
                      diff_sha256=_diff_sha(copy, w["base_sha"], tip2)),
             af.verdict(branch=wt.branch, candidate_id="candidate-b", role="security_reviewer",
                        reasoning="Correct."),
             reviewed(copy, tip2, candidate_id="candidate-b"),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(r2)
    stages.note_revision("run-1", revision_run_id="run-2")
    with revision.locked(r1):
        rid = _records("changes_requested")[-1]["request_id"]
        revision.append(r1, {"event": "revision_requested", "request_id": rid,
                             "revision": 2, "feedback": FEEDBACK, "candidate": base,
                             "session_id": "conv-world"})
        revision.append(r1, {"event": "revision_planned", "request_id": rid,
                             "revision": 2, "plan": {"must_change": ["add an empty-list test"],
                                                     "must_stay_unchanged": ["total() itself"],
                                                     "tests_to_update": [],
                                                     "tests_to_rerun": ["tests/test_total.py"]},
                             "plan_sha256": "0" * 64})
        revision.append(r1, {"event": "revision_started", "request_id": rid,
                             "revision": 2, "run_id": "run-2"})
    assert out["ok"]
    return tip2


# Returns the sha256 of the diff base..tip in repo, as the Approve tab's diff reads it.
def _diff_sha(repo, base, tip):
    from harness.runtime import git_ops

    return git_ops.diff_between(repo, base, tip).sha256


# A revised candidate awaits a fresh approval on its own run only: run-1 (changes requested)
# shows the revision as ready with a link to run-2 and offers no Git action; run-2's header
# names it Revision 1 of run-1 (these runs have no conversation, so no run numbers), its Approve
# tab offers the Git actions with Approve, and its Review tab compares it with the original
# candidate (only the file the revision changed). Activity on
# run-1 has the change request with its feedback and the Task Planner's revision plan; on run-2,
# the revision started from run-1's candidate.
@pytest.mark.parametrize("size", list(SIZES))
def test_a_revised_candidate_awaits_a_fresh_approval_in_its_own_run(ui, tmp_path, size):
    tip2 = _revision_run(ui)
    fake = ui["fake"]
    spawned = _capture(ui)
    p1 = _open(ui, tmp_path, size, ready="""await until(() => (document.querySelector('[data-part=revision-state]') || {dataset: {}}).dataset.phase === 'ready', 30000); return 1""")
    try:
        one = p1.js("""const q = s => document.querySelector(s);
          return {said: q('[data-part=revision-said]').innerText, link: (q('[data-part=revision-run] a') || {dataset: {}}).dataset.run || '',
            approve: !!q('#approve'), actions: document.querySelectorAll('input[name=apv-action]').length,
            rc: !!q('#request-changes'), head: q('[data-part=run-headline]').innerText,
            revisedIn: (q('[data-part=revised-in]') || {}).innerText || '', text: document.body.innerText, thread: q('#thread').innerText,
            side: (await loadSidebar(), runItem(sidebarData.runs.find(x => x.run_id === 'run-1')).meta)}""")
        act1 = p1.js("""selectTab('activity'); await until(() => document.querySelector('[data-part=activity-feedback]'), 30000);
          return [...document.querySelectorAll('[data-part=timeline] li')].map(li => li.innerText).join('\\n')""")
        assert not p1.errors, p1.errors
    finally:
        p1.close()
    p2 = _open(ui, tmp_path, size, run_id="run-2")
    try:
        two = p2.js("""const q = s => document.querySelector(s);
          return {of: (q('[data-part=revision-of]') || {}).innerText || '', approve: q('#approve').textContent,
            actions: [...document.querySelectorAll('input[name=apv-action]')].map(r => r.value), rc: !!q('#request-changes'),
            sentence: q('[data-part=approve-sentence]').textContent}""")
        _shot(p2, "7-revised-candidate-approve", size, "[data-part=approve-decision]")
        cmp = p2.js("""selectTab('review'); await until(() => document.querySelector('[data-part=revision-compare]'), 30000);
          const d = document.querySelector('[data-part=revision-compare]'); d.open = true;
          await until(() => d.querySelector('[data-part=revision-compare-line]') || d.querySelector('[data-part=error-box]'), 30000);
          await until(() => d.querySelector('[data-part=file-group]') || d.querySelector('[data-part=error-box]'), 30000);
          const g = d.querySelector('[data-part=file-group]'); if (g) g.open = true;
          return {summary: d.querySelector('summary').innerText, line: (d.querySelector('[data-part=revision-compare-line]') || {}).innerText || '',
            err: (d.querySelector('[data-part=error-box]') || {}).innerText || '',
            files: [...d.querySelectorAll('details.dfile2')].map(x => x.dataset.path)}""")
        _shot(p2, "4-review-compared-with-revision-1", size, "[data-part=revision-compare]")
        act2 = p2.js("""selectTab('activity'); await until(() => document.querySelector('[data-part=timeline] li'), 30000);
          return [...document.querySelectorAll('[data-part=timeline] li')].map(li => li.innerText).join('\\n')""")
        assert not p2.errors, p2.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        p2.close()
    assert one["said"] == "The revised candidate is ready for your review.", one
    # "Changes requested" said once on the older run's page (its header), with the link kept.
    assert one["thread"].count("Changes requested") == 1 and one["head"].startswith("Changes requested"), one
    assert one["link"] == "run-2" and "are in revision 1" in one["revisedIn"].lower(), one
    assert "run-2" not in one["revisedIn"] and "run 2" not in one["revisedIn"].lower(), one
    assert not one["approve"] and one["actions"] == 0 and not one["rc"], one
    assert one["side"].startswith("Revised in a later run"), one
    assert not any(w in one["text"] for w in PUBLISHING), one["text"]
    assert "Changes requested (Revision 1)" in act1 and "Keep total() returning the plain sum." in act1, act1
    assert "The Task Planner planned Revision 1: change: add an empty-list test" in act1, act1
    assert two["of"] == "Revision 1 of the run it revises, with your requested changes.", two
    assert "run-1" not in two["of"] and "run 1" not in two["of"].lower(), two
    assert two["approve"].startswith("Approve") and "draft_pr" in two["actions"] and two["rc"], two
    assert cmp["summary"] == "Compared with the original candidate" and not cmp["err"], cmp
    assert "1 file changed" in cmp["line"] and tip2[:12] in cmp["line"], cmp
    assert cmp["files"] == ["tests/test_total.py"], cmp
    assert "Revision 1 started from candidate" in act2 and "run-1" in act2, act2
    assert spawned == [] and _mutations(fake) == [], fake.calls


# After publication: run-1's draft pull request is open, so its Approve tab shows the pull
# request as GitHub reports it and, apart, Request changes, which keeps everything on GitHub.
# The revision run-2 is then offered only as "Update the pushed branch" (no new branch or pull
# request); approving it pushes the revised commit onto the same branch as a fast-forward of the
# commit run-1 pushed, and the open pull request shows it. Nothing is force-pushed, no second
# pull request is opened, nothing is merged or closed.
def test_after_publication_a_revision_updates_the_same_branch_after_a_fresh_approval(ui, tmp_path):
    from harness.github.client import GitHubClient
    from tests.support.github_world import _publish
    from tests.ui.test_approve_git_ui import _run_next

    w, fake = ui["world"], ui["fake"]
    _publish(w, client=GitHubClient(TOKEN, api="https://api.test", transport=fake))
    [pr] = fake.pulls
    pushed = git(w["bare"], "rev-parse", "haskap/run-1")
    rv = _revisions(ui)
    p1 = _open(ui, tmp_path, ready="""await until(() => document.querySelector('[data-part=after-publication] #request-changes'), 60000); return 1""")
    try:
        p1.js(f"""const s = document.querySelector('[data-part=after-publication]'); s.querySelector('#request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input'));
          document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=revision-state]'), 30000); return 1""")
        one = p1.js("""const q = s => document.querySelector(s);
          return {kept: (q('[data-part=revision-kept]') || {}).innerText || '', published: !!q('[data-part=published]'),
            merge: !!q('#merge'), text: document.body.innerText}""")
        assert not p1.errors, p1.errors
    finally:
        p1.close()
    tip2 = _revision_run(ui, request=False)
    spawned = _capture(ui)
    p2 = _open(ui, tmp_path, run_id="run-2", ready="""await until(() => document.querySelector('[data-part=approve-sentence][data-source=server]')
      && document.getElementById('apv-commit-msg'), 60000); return 1""")
    try:
        two = p2.js("""const q = s => document.querySelector(s);
          return {actions: [...document.querySelectorAll('input[name=apv-action]')].map(r => r.value),
            branch: (q('[data-part=dest-follow-up] .v') || {}).innerText || '', sentence: q('[data-part=approve-sentence]').textContent,
            button: q('#approve').textContent}""")
        _shot(p2, "8-update-the-pushed-branch", "desktop", "[data-part=approve-decision]")
        p2.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
          await until(() => !document.getElementById('approve').disabled, 30000); document.getElementById('approve').click(); return 1""")
        code, _ = _run_next(ui, spawned)
        assert not p2.errors, p2.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        p2.close()
    assert "pull request" in one["kept"].lower() and one["published"] and not one["merge"], one
    assert not any(x in one["text"] for x in PUBLISHING), one["text"]
    assert len(rv.started) == 1
    # Only the update of the pushed branch publishes (a local commit stays possible).
    assert "push_revision" in two["actions"] and set(two["actions"]) <= {"push_revision", "prepare_commit"}, two
    assert "haskap/run-1" in two["branch"] and pushed[:12] in two["branch"], two
    assert two["button"] == "Approve and update the branch", two
    assert code == 0
    head = git(w["bare"], "rev-parse", "haskap/run-1")
    assert head != pushed and git(w["bare"], "rev-parse", head + "^") == pushed
    assert git(w["bare"], "rev-parse", head + "^{tree}") == git(w["copy"], "rev-parse", tip2 + "^{tree}")
    assert len(fake.pulls) == 1 and fake.pulls[0]["number"] == pr["number"] and fake.merges == []
    assert not [c for c in fake.calls if c[0] == "DELETE"], fake.calls


# Help has concise entries for Request changes, the progress after a decision, revisions and
# revising after publication, each reached at its own address; none for Reject and stop.
@pytest.mark.parametrize("size", list(SIZES))
def test_help_explains_request_changes_reject_and_revisions(ui, tmp_path, size):
    page = _open(ui, tmp_path, size, tab="activity", ready="return 1")
    try:
        got = {}
        for hid in ("request-changes", "approval-progress", "revisions", "revise-after-publication"):
            got[hid] = page.js(f"""location.hash = '#help/{hid}';
              await until(() => document.activeElement && document.activeElement.id === 'help-h-{hid}', 15000);
              return document.getElementById('help-{hid}').innerText""")
        _shot(page, "5-help-request-changes", size, "#help-request-changes")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Submit changes" in got["request-changes"] and "empty request" in got["request-changes"], got
    assert "Sending…" in got["approval-progress"] and "Reject" not in "".join(got.values()), got
    assert "fresh approval" in got["revisions"] and "new independent reviews" in got["revisions"], got
    assert "fast-forward" in got["revise-after-publication"] and "force-push" in got["revise-after-publication"], got
    for text in got.values():
        assert "\u2014" not in text and "\u2013" not in text, text
