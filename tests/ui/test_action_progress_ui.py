# tests/ui/test_action_progress_ui.py
# Purpose: Checks in Chrome the Approve tab's acknowledgement of each decision and its stage
#   indicator: every action says "Sending…" at once and nothing more until the server answers, a
#   double press sends one request, the server's acceptance is said ("Approval recorded. …",
#   "Request received. …") and its refusal gives the button back with the reason; each Git
#   operation's stages are the ones its journal holds (no pull request stage for Prepare commit or
#   Commit and push), in progress and completed; a revision's stages follow its journal and its
#   run's records, a quiet but living revision run stays working and one whose process is gone is
#   stopped; the stages are drawn again from the server after a reload, a new browser and a UI
#   restart; reduced motion stops the spinner; no Reject and stop is offered anywhere on the tab,
#   and a candidate rejected earlier still reads rejected.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server runs over the published-run world (tests/support/github_world.py, signed in,
# GitHub stood in). The `harness publish --authorization` child an approval starts is captured
# and run in process (tests/ui/test_approve_git_ui.py _run_next). A held request is a fetch the
# page sent that the test releases later (_hold), so the page's state before the server answers
# can be read. Revision runs are written as a revision run records itself; whether a revision
# run's process is alive is the server's own check (UIState.live_identity), stood in here.
# HASKAP_TEST_SHOTS names a directory for screenshots (desktop 1280x900, phone 390x844).

from __future__ import annotations

import subprocess
import threading
from datetime import UTC, datetime, timedelta

import pytest

from harness.github import auth
from harness.github import publish as pub
from harness.github.record import hold_lock, read_publication
from harness.record import events
from harness.record import revision as rev
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.github_world import TOKEN, _authorize, git, post
from tests.support.shots import shots_folder
from tests.ui.test_approve_git_ui import PUBLISHED, READY, _capture, _choose, _run_next
from tests.ui.test_request_changes_ui import FEEDBACK, _revisions

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("action-progress")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
RUN = "run-1"
# Each Approve action, its stage ids and the heading of what it made.
STAGES = {
    "prepare_commit": ["authorized", "validate", "prepare", "done"],
    "push_branch": ["authorized", "validate", "prepare", "check_repository", "push", "done"],
    "draft_pr": ["authorized", "validate", "prepare", "check_repository", "push", "open_pr", "done"],
    "ready_pr": ["authorized", "validate", "prepare", "check_repository", "push", "open_pr", "done"],
}
# The indicator inside a section, as a test reads it.
READ = """(sel) => { const p = document.querySelector(sel); if (!p || p.hidden) return null;
  return {state: p.dataset.state, current: p.dataset.current, kind: p.dataset.kind,
    words: (p.querySelector('[data-part=progress-words]') || {}).innerText || '',
    stages: [...p.querySelectorAll('li[data-stage]')].map(li => [li.dataset.stage, li.dataset.state]),
    labels: [...p.querySelectorAll('li[data-stage]')].map(li => li.innerText),
    quiet: !!p.querySelector('[data-part=progress-quiet]'), elapsed: !!p.querySelector('[data-part=progress-elapsed]'),
    activity: !!p.querySelector('[data-part=progress-activity]')}; }"""


# Opens a signed-in Chrome page on the run's tab at base (the UI's, else another server's),
# waiting for ready (JS returning truthy). Returns: the Page.
def _open(ui, tmp_path, name="desktop", tab="approve", ready=READY, base=None, run_id=RUN):
    from tests.support.browser import Page

    auth.save_token(TOKEN)
    page = Page(tmp_path / f"chrome-{name}", *SIZES["desktop"])
    signin.open_signed_in(page, base or ui, f"/#run/{run_id}/{tab}")
    if ready:
        page.js(ready)
    return page


# Saves name at both sizes when screenshots are wanted, with selector scrolled to the top.
def _shot(page, name, selector=None):
    if not SHOTS.parts:
        return
    for size, (w, h) in SIZES.items():
        page.size(w, h)
        if selector:
            page.js(f"await until(() => document.querySelector({selector!r}), 15000);"
                    f" document.querySelector({selector!r}).scrollIntoView({{block: 'start'}});"
                    " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / f"{name}-{size}.png")
    page.size(*SIZES["desktop"])


# Makes the page hold every POST to a URL ending in suffix until window.release() (which also
# stops holding), counting them in window.sent[suffix]; every decision acknowledgement the page
# shows from now on is collected in window.acks.
def _hold(page, suffix):
    page.js(f"""window.sent = window.sent || {{}}; window.held = []; window.acks = window.acks || [];
      const real = window.__realFetch || window.fetch; window.__realFetch = real;
      window.fetch = (url, o) => {{ if (o && o.method === 'POST' && String(url).split('?')[0].endsWith({suffix!r})) {{
          window.sent[{suffix!r}] = (window.sent[{suffix!r}] || 0) + 1;
          return new Promise(res => window.held.push(() => res(real(url, o)))); }}
        return real(url, o); }};
      window.release = () => {{ window.fetch = real; const h = window.held; window.held = []; h.forEach(f => f()); return h.length; }};
      if (!window.__ackSeen) {{ window.__ackSeen = new MutationObserver(() => document.querySelectorAll('[data-part=decision-ack]')
          .forEach(a => {{ if (!window.acks.includes(a.innerText)) window.acks.push(a.innerText); }}));
        window.__ackSeen.observe(document.body, {{subtree: true, childList: true, characterData: true}}); }}
      return 1""")


# Presses the control selector twice at once and reads the page one frame later: the control's
# text and state, the acknowledgement shown, and whether anything shown says the server accepted
# it. The screen-reader regions (#announce, #announce-alert) are left out: they may still say the
# previous operation's progress, as announced earlier.
def _press(page, selector):
    return page.js(rf"""const b = document.querySelector({selector!r}); b.click(); b.click();
      await new Promise(r => requestAnimationFrame(r));
      const ack = document.querySelector('[data-part=decision-ack]');
      const said = ['announce', 'announce-alert'].map(id => document.getElementById(id)).filter(Boolean);
      const shown = said.reduce((t, a) => a.innerText ? t.replace(a.innerText, '') : t, document.body.innerText);
      return {{text: b.isConnected ? b.textContent : '(redrawn)', disabled: b.disabled, ack: ack ? [ack.dataset.state, ack.innerText] : null,
        claimed: /Approval recorded\.|Request received\./.test(shown)}}""")


# Draws the run page again from the server.
def _redraw(page):
    page.js("lastLiveKey = 'an earlier answer'; await renderRun(view.id); return 1")


# Ticks "I have reviewed this change" and waits for Approve to be enabled.
def _ready_to_approve(page):
    page.js("""const r = document.getElementById('ack-read'); if (!r.checked) r.click();
      await until(() => !document.getElementById('approve').disabled, 30000); return 1""")


# Each Approve action: pressed twice, the next frame says "Sending…" on the button and under it
# and claims nothing; one request is sent; once the server recorded it the page says "Approval
# recorded. Validating candidate." and the in-flight indicator lists only that operation's
# stages, the approval recorded and validation under way; after the publisher ran, the published
# section shows the same stages completed and the heading in the Git words (never "Published").
@pytest.mark.parametrize("action", list(STAGES))
def test_every_approval_is_acknowledged_at_once_then_shows_its_own_stages(ui, tmp_path, action):
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _choose(page, action)
        _ready_to_approve(page)
        _hold(page, "/git/authorize")
        pending = _press(page, "#approve")
        if action == "draft_pr":
            _shot(page, "1-pending-acknowledgement", "[data-part=approve-decision]")
        assert page.js("return window.release()") == 1
        flight = page.js(f"""await until(() => {{ const p = document.querySelector('[data-part=in-flight] [data-part=action-progress]');
            return p && !p.hidden && p.querySelectorAll('li[data-stage]').length; }}, 30000);
          await loadSidebar();
          const row = document.querySelector('[data-part=side-row][href="#run/run-1"]');
          return {{p: ({READ})('[data-part=in-flight] [data-part=action-progress]'), sent: window.sent['/git/authorize'], acks: window.acks,
            head: document.querySelector('[data-part=run-headline]').innerText, why: (document.querySelector('[data-part=run-why]') || {{}}).innerText || '',
            row: row ? row.innerText : '', waiting: !!document.querySelector('#jobs [data-part=waiting] a.conv[data-id="run-1"]')}}""")
        if action == "draft_pr":
            _shot(page, "2-publication-in-progress", "[data-part=in-flight]")
        code, _ = _run_next(ui, spawned)
        _redraw(page)
        page.js(PUBLISHED)
        done = page.js(f"""await until(() => {{ const p = document.querySelector('[data-part=published] [data-part=action-progress]');
            return p && !p.hidden && p.dataset.state === 'done'; }}, 30000);
          return {{p: ({READ})('[data-part=published] [data-part=action-progress]'),
            head: document.querySelector('[data-part=published-head]').innerText}}""")
        if action == "draft_pr":
            _shot(page, "3-publication-completed", "[data-part=published]")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert pending["text"] == "Sending…" and pending["disabled"] is True, pending
    assert pending["ack"] == ["sending", "Sending your approval…"] and not pending["claimed"], pending
    assert flight["sent"] == 1 and len(spawned) == 1, flight
    assert "Approval recorded. Validating candidate." in flight["acks"], flight
    p = flight["p"]
    assert [s for s, _ in p["stages"]] == STAGES[action], p
    assert p["stages"][0] == ["authorized", "done"] and p["stages"][1] == ["validate", "active"], p
    assert all(st == "pending" for _, st in p["stages"][2:]), p
    assert p["words"] == "Approval recorded. Validating candidate." and p["state"] == "working", p
    # The header and the sidebar say the stage the record shows: publishing, not waiting for you.
    assert flight["head"] == "Publishing: validating the candidate", flight
    assert "Publishing" in flight["row"] and not flight["waiting"], flight
    assert p["elapsed"] and p["activity"], p
    if action in ("prepare_commit", "push_branch"):
        assert not any("pull request" in x.lower() for x in p["labels"]), p
    assert code == 0
    assert [s for s, _ in done["p"]["stages"]] == STAGES[action], done
    assert all(st == "done" for _, st in done["p"]["stages"]), done
    head = done["head"]
    assert not head.startswith("Published"), head
    assert {"prepare_commit": head == "Commit prepared locally",
            "push_branch": head.startswith("Pushed to branch haskap/"),
            "draft_pr": head == "Draft pull request #1 opened",
            "ready_pr": head.startswith("Pull request #1 ")}[action], head


# Mark ready for review and Merge: each pressed twice says "Sending…" at once and sends one
# request; once recorded, "Approval recorded. …" and the in-flight stages of that operation only
# (checking the pull request, then marking it ready or merging it); "Merged" is said only after
# GitHub merged it.
def test_mark_ready_and_merge_are_acknowledged_at_once(ui, tmp_path):
    fake = ui["fake"]
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _ready_to_approve(page)
        page.js("document.getElementById('approve').click(); return 1")
        assert _run_next(ui, spawned)[0] == 0
        page.js(PUBLISHED)
        [pr] = fake.pulls
        fake.check_runs[pr["head"]["sha"]] = [{"name": "ci", "status": "completed", "conclusion": "success"}]
        page.js("await until(() => document.getElementById('mark-ready') && !document.getElementById('mark-ready').disabled, 30000); return 1")
        _hold(page, "/git/authorize")
        ready_pending = _press(page, "#mark-ready")
        page.js("return window.release()")
        ready_flight = page.js(f"""await until(() => {{ const p = document.querySelector('[data-part=in-flight] [data-part=action-progress]');
            return p && !p.hidden && p.querySelectorAll('li[data-stage]').length; }}, 30000);
          return {{p: ({READ})('[data-part=in-flight] [data-part=action-progress]'), sent: window.sent['/git/authorize'], acks: window.acks}}""")
        assert _run_next(ui, spawned, start=1)[0] == 0
        _redraw(page)
        page.js("""await until(() => document.getElementById('merge'), 60000);
          document.getElementById('ack-merge').click(); await until(() => !document.getElementById('merge').disabled, 30000); return 1""")
        _hold(page, "/git/authorize")
        merge_pending = _press(page, "#merge")
        before_merge = page.js("return [document.querySelector('[data-part=published-head]').innerText, document.querySelector('[data-part=pub-state] .v').dataset.state]")
        page.js("return window.release()")
        merge_flight = page.js(f"""await until(() => {{ const p = document.querySelector('[data-part=in-flight] [data-part=action-progress]');
            return p && !p.hidden && p.querySelectorAll('li[data-stage]').length; }}, 30000);
          return {{p: ({READ})('[data-part=in-flight] [data-part=action-progress]'), sent: window.sent['/git/authorize'], acks: window.acks}}""")
        assert _run_next(ui, spawned, start=2)[0] == 0
        _redraw(page)
        merged = page.js("""await until(() => document.querySelector('[data-part=pub-state] .v[data-state=merged]'), 60000);
          return document.querySelector('[data-part=published-head]').innerText""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    for pend in (ready_pending, merge_pending):
        assert pend["text"] == "Sending…" and pend["disabled"] and not pend["claimed"], pend
        assert pend["ack"] == ["sending", "Sending your approval…"], pend
    assert ready_flight["sent"] == 1 and merge_flight["sent"] == 2, (ready_flight, merge_flight)
    assert "Approval recorded. Marking the pull request ready for review." in ready_flight["acks"], ready_flight
    assert "Approval recorded. Merging the pull request." in merge_flight["acks"], merge_flight
    assert [s for s, _ in ready_flight["p"]["stages"]] == ["authorized", "check_pr", "mark_ready", "done"], ready_flight
    assert [s for s, _ in merge_flight["p"]["stages"]] == ["authorized", "check_pr", "merge", "done"], merge_flight
    assert ready_flight["p"]["words"] == "Approval recorded. Checking pull request #1.", ready_flight
    # Not said to be merged while the merge is only being sent.
    assert "merged" not in before_merge[0].lower() and before_merge[1] != "merged", before_merge
    assert merged == "Pull request #1 merged", merged


# A refusal gives the control back at once with the server's words: Approve's label, enabled,
# the reason under it, nothing in flight, and pressing again sends a new request; Submit changes
# keeps the text, says why, and is enabled again.
def test_a_refusal_restores_the_control_with_the_servers_reason(ui, tmp_path):
    state = ui["state"]
    real = state.git_authorize
    said = {"started": False, "kind": "protected", "error": "GitHub refused the push: the branch is protected",
            "recovery": "Choose another branch name."}
    state.git_authorize = lambda run_id, body: (409, said)
    _revisions(ui)
    spawned = _capture(ui)
    page = _open(ui, tmp_path)
    try:
        _ready_to_approve(page)
        label = page.js("return document.getElementById('approve').textContent")
        _hold(page, "/git/authorize")
        _press(page, "#approve")
        page.js("return window.release()")
        refused = page.js("""await until(() => document.querySelector('[data-part=approve-result] [data-part=error-box]'), 30000);
          // (Enabled again once the server's preview of the values is read again.)
          await until(() => !document.getElementById('approve').disabled, 30000);
          const b = document.getElementById('approve');
          return {text: b.textContent, disabled: b.disabled, said: document.querySelector('[data-part=approve-result]').innerText,
            flight: !!document.querySelector('[data-part=in-flight]'), acks: window.acks}""")
        _hold(page, "/git/authorize")
        page.js("document.getElementById('approve').click(); await new Promise(r => setTimeout(r, 200)); window.release(); return 1")
        again = page.js("""await until(() => document.querySelector('[data-part=approve-result] [data-part=error-box]'), 30000);
          return window.sent['/git/authorize']""")
        # Request changes refused: another tab declined meanwhile, so the page is stale.
        page.js(f"""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input')); return 1""")
        status, _ = post(ui, f"/api/run/{RUN}/git/decline", {"operation": "open_pr"})
        assert status == 200
        rc = page.js("""document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=rc-result] [data-part=error-box]'), 30000);
          const b = document.getElementById('rc-submit');
          return {text: b.textContent, disabled: b.disabled, kept: document.getElementById('rc-feedback').value,
            cancel: document.getElementById('rc-cancel').disabled, said: document.querySelector('[data-part=rc-result]').innerText}""")
        assert not page.errors, page.errors
    finally:
        state.git_authorize = real
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert refused["text"] == label and refused["disabled"] is False and not refused["flight"], refused
    assert "the branch is protected" in refused["said"] and "Choose another branch name." in refused["said"], refused
    assert not any(a.startswith("Approval recorded") for a in refused["acks"]), refused
    assert again == 2 and spawned == []
    assert rc["text"] == "Submit changes" and rc["disabled"] is False and rc["kept"] == FEEDBACK, rc
    assert rc["cancel"] is False and "changed since this page read it" in rc["said"], rc


# Submit changes pressed twice: "Sending…" at once, one request; once recorded, "Request
# received. Preparing the revision." and the revision's stages (its feedback received, the
# planning under way), with no Git publishing stage.
def test_request_changes_is_acknowledged_at_once(ui, tmp_path):
    rv = _revisions(ui)
    page = _open(ui, tmp_path)
    try:
        page.js(f"""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input')); return 1""")
        _hold(page, "/git/request-changes")
        pending = _press(page, "#rc-submit")
        assert page.js("return window.release()") == 1
        got = page.js(f"""await until(() => {{ const p = document.querySelector('[data-part=revision-state] [data-part=action-progress]');
            return p && !p.hidden && p.querySelectorAll('li[data-stage]').length; }}, 30000);
          return {{p: ({READ})('[data-part=revision-state] [data-part=action-progress]'), sent: window.sent['/git/request-changes'],
            acks: window.acks, text: document.getElementById('panel-approve').innerText}}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert pending["text"] == "Sending…" and pending["disabled"] and not pending["claimed"], pending
    assert pending["ack"] == ["sending", "Sending your request…"], pending
    assert got["sent"] == 1 and len(rv.started) == 1, got
    assert "Request received. Preparing the revision." in got["acks"], got
    p = got["p"]
    assert p["kind"] == "revision" and p["current"] == "planning" and p["state"] == "working", p
    assert p["stages"][:2] == [["feedback", "done"], ["planning", "active"]], p
    assert not any(w in got["text"] for w in ("Publishing branch", "Creating pull request", "Preparing commit")), got


# Times before now, as records write them.
def _ago(seconds):
    return datetime.now(UTC) - timedelta(seconds=seconds)


# Writes a revision of run-1 as far as its run's tests (records ago seconds old): run-1's change
# request (publication record) and its revision journal (requested with its facts, planning,
# planned, started as run-2), and run-2's own records (its start, the revision, its builder,
# then its tests starting). Returns the change request id.
def _revision_in_progress(ui, ago=600.0):
    from harness.github import stages
    from harness.github.publish import Locations

    w = ui["world"]
    tip = w["tip"]
    tree = git(w["copy"], "rev-parse", f"{tip}^{{tree}}")
    r1 = w["run_dir"]
    where = Locations.of(ui["config"], tickets_root=ui["state"].tickets_root)
    stages.request_changes(r1, {"candidate_id": "candidate-a", "candidate_commit": tip,
                                "candidate_tree": tree, "feedback": FEEDBACK,
                                "request_id": "rc-prog-1"}, where=where)
    cand = {"candidate_id": "candidate-a", "branch": "harness/run-1/abc1234567", "commit": tip,
            "tree": tree, "base": w["base_sha"]}

    # The time s seconds before the revision run's newest record.
    def t(s):
        return _ago(ago + s).isoformat()

    for rec in ({"event": "revision_requested", "request_id": "rc-prog-1", "revision": 2,
                 "feedback": FEEDBACK, "candidate": cand, "session_id": "conv-x",
                 "facts": {"files": ["src/app.py"], "feedback": FEEDBACK}, "ts": t(60)},
                {"event": "revision_planning", "request_id": "rc-prog-1", "ts": t(50)},
                {"event": "revision_planned", "request_id": "rc-prog-1", "revision": 2,
                 "plan": {"change": ["add a test"]}, "plan_sha256": "0" * 64, "ts": t(40)},
                {"event": "revision_started", "request_id": "rc-prog-1", "revision": 2,
                 "run_id": "run-2", "ts": t(30)}):
        rev.append_journal(r1, rec)
    stages.note_revision(RUN, revision_run_id="run-2")
    r2 = r1.parent / "run-2"
    af.write(r2, af.run_start(objective="fix total", resumed_from="run-1", ts=_ago(ago + 29)),
             events.RevisionStarted(parent_run_id="run-1", revision=2, request_id="rc-prog-1",
                                    feedback=FEEDBACK, baseline=cand, ts=_ago(ago + 28)),
             events.RoundStart(ticket_id="T-1", round=1, ts=_ago(ago + 20)),
             events.RoleStarted(stage="build", role="builder", ticket_id="T-1", round=1,
                                builder_id="builder-a", ts=_ago(ago + 19)),
             events.RoleEnded(stage="build", role="builder", outcome="ok", ticket_id="T-1",
                              round=1, builder_id="builder-a", ts=_ago(ago + 10)),
             events.CheckStarted(check="tests", ticket_id="T-1", round=1,
                                 candidate_id="candidate-b", ts=_ago(ago)))
    return "rc-prog-1"


# Makes the server's check of a revision run's process say run-2 runs while alive["v"] is true.
def _run2_alive(state, alive):
    real = state.live_identity
    state.live_identity = lambda key: (object() if alive["v"] else None) if key == "run-2" else real(key)
    return real


# A revision under way, from its records: Feedback received, Reviewing existing work, Planning
# changes and Revising candidate done, Running checks active, Review independently and Ready for
# your review to come. Its run has written nothing for ten minutes but its process runs: still
# working, said to be quiet, never stopped. The same after a reload, in a new browser and on a UI
# started again. Once its process is gone, the indicator says stopped (no spinner) and what to do.
def test_revision_stages_follow_its_records_and_a_dead_run_reads_stopped(ui, tmp_path):
    _revision_in_progress(ui)
    alive = {"v": True}
    _run2_alive(ui["state"], alive)
    want = [["feedback", "done"], ["facts", "done"], ["planning", "done"], ["revising", "done"],
            ["checks", "active"], ["review", "pending"], ["ready", "pending"]]
    sel = "[data-part=revision-state] [data-part=action-progress]"
    wait = f"""await until(() => {{ const p = document.querySelector('{sel}'); return p && !p.hidden && p.dataset.current === 'checks'; }}, 60000);
      return ({READ})('{sel}')"""
    page = _open(ui, tmp_path, ready=None)
    other = second = None
    try:
        working = page.js(wait)
        _shot(page, "4-revision-in-progress", "[data-part=revision-state]")
        page.call("Page.reload")
        page.js("await until(() => document.querySelector('[data-part=approve-candidate]'), 60000); return 1")
        reloaded = page.js(wait)
        other = _open(ui, tmp_path, name="second-browser", ready=None)
        browser = other.js(wait)
        second_ui = _second_ui(ui, tmp_path)
        _run2_alive(second_ui["state"], alive)
        second = _open(second_ui, tmp_path, name="after-restart", ready=None)
        restarted = second.js(wait)
        alive["v"] = False
        _redraw(page)
        stopped = page.js(f"""await until(() => {{ const p = document.querySelector('{sel}'); return p && !p.hidden && p.dataset.state === 'stopped'; }}, 60000);
          await loadSidebar();
          const text = document.getElementById('panel-approve').innerText, count = w => text.split(w).length - 1;
          return {{p: ({READ})('{sel}'), spinning: document.querySelectorAll('{sel} .apv-mk[data-state=active]').length,
            why: count('ended without writing its record'), approve: count('approve it, or request changes again') + count('approve this candidate as it is'),
            note: [...document.querySelectorAll('.run-note')].map(n => n.innerText).join(' | '),
            row: (document.querySelector('[data-part=side-row][href="#run/run-1"]') || {{}}).innerText || ''}}""")
        _shot(page, "5-revision-stopped", "[data-part=revision-state]")
        for pg in (page, other, second):
            assert not pg.errors, pg.errors
    finally:
        for pg in (page, other, second):
            if pg is not None:
                pg.close()
    for got in (working, reloaded, browser, restarted):
        assert got["stages"] == want and got["state"] == "working" and got["kind"] == "revision", got
        assert got["quiet"] is True and got["activity"], got
        assert [x.split("(")[0].strip() for x in got["labels"]] == [
            "Feedback received", "Reviewing existing work", "Planning changes", "Revising candidate",
            "Running checks", "Review independently", "Ready for your review"], got
    assert stopped["p"]["stages"][4] == ["checks", "paused"] and stopped["spinning"] == 0, stopped
    assert not any(st in ("active", "pending") for _, st in stopped["p"]["stages"]), stopped
    assert stopped["p"]["words"].startswith("Revision 1 was stopped. Its process"), stopped
    # Each said once; the header note says the revision's state, not "its work continues".
    assert stopped["why"] == 1 and stopped["approve"] == 1, stopped
    assert "Revision 1 stopped." in stopped["note"] and "continues" not in stopped["note"], stopped
    assert "Revising" not in stopped["row"], stopped


# Serves a second UI over the same runs and settings (a UI started again: nothing of the first
# one's memory), signed in. Returns {"base", "state", "session"}; the server stops with the test.
def _second_ui(ui, tmp_path):
    from harness.ui import server

    srv = server.serve(config=ui["config"], config_path=ui["state"].config_path,
                       tickets_root=ui["state"].tickets_root, port=0)
    state = srv.RequestHandlerClass.state
    state.github_api, state.github_transport = "https://api.test", ui["fake"]
    state.github_git, state.clones_root = ui["world"]["git_base"], tmp_path / "ui2-clones"
    state.target_override = ui["world"]["clone"]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    _SERVERS.append(srv)
    return {"base": base, "state": state, "session": signin.owner_session(base)}


_SERVERS: list = []


# Stops the second UIs a test started.
@pytest.fixture(autouse=True)
def _stop_second_uis():
    yield
    while _SERVERS:
        srv = _SERVERS.pop()
        srv.shutdown()
        srv.server_close()


# A publication whose publisher holds the publish lock and has reached its push: the indicator
# says it pushes the commit, with the earlier stages done and the push spinning; with
# prefers-reduced-motion the same mark does not turn (a still mark, no transition). A UI started
# again reads the same from the record and the lock; once the publisher is gone (the lock
# released, nothing recorded) the stage reads stopped with what to do, never an endless spinner.
def test_publication_in_progress_reduced_motion_and_a_gone_publisher(ui, tmp_path):
    from harness.github.stages import _Journal

    a = _authorize(ui["world"], operation="open_pr")
    j = _Journal(RUN, a["auth_id"])
    for step in ("prepare", "check_repository"):
        j.start(step)
        j.done(step)
    j.start("push")
    sel = "[data-part=in-flight] [data-part=action-progress]"
    wait = f"""await until(() => {{ const p = document.querySelector('{sel}'); return p && !p.hidden && p.dataset.current === 'push'; }}, 60000);
      const m = document.querySelector('{sel} li[data-stage=push] .apv-mk'), cs = getComputedStyle(m), after = getComputedStyle(m, '::after');
      return {{p: ({READ})('{sel}'), animation: cs.animationName, duration: cs.animationDuration, dot: after.content, transition: cs.transitionDuration}}"""
    page = second = None
    with hold_lock(RUN) as taken:
        assert taken
        try:
            page = _open(ui, tmp_path, ready=None)
            moving = page.js(wait)
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": "reduce"}])
            still = page.js(wait)
            _shot(page, "6-reduced-motion", "[data-part=in-flight]")
            page.call("Emulation.setEmulatedMedia", features=[])
            second_ui = _second_ui(ui, tmp_path)
            second = _open(second_ui, tmp_path, name="after-restart", ready=None)
            restarted = second.js(wait)
        except BaseException:
            for pg in (page, second):
                if pg is not None:
                    pg.close()
            raise
    try:
        _redraw(page)
        gone = page.js("""await until(() => document.querySelector('[data-part=publish-failed] [data-part=action-progress]:not([hidden])'), 60000);
          const p = document.querySelector('[data-part=publish-failed] [data-part=action-progress]');
          return {state: p.dataset.state, stages: [...p.querySelectorAll('li[data-stage]')].map(li => [li.dataset.stage, li.dataset.state]),
            spinning: p.querySelectorAll('.apv-mk[data-state=active]').length, tryAgain: !!document.getElementById('git-try-again')}""")
        _shot(page, "7-publication-stopped", "[data-part=publish-failed]")
        for pg in (page, second):
            assert not pg.errors, pg.errors
    finally:
        for pg in (page, second):
            pg.close()
    for got in (moving, restarted):
        p = got["p"]
        assert p["stages"] == [["authorized", "done"], ["validate", "done"], ["prepare", "done"],
                               ["check_repository", "done"], ["push", "active"], ["open_pr", "pending"],
                               ["done", "pending"]], p
        assert p["words"] == "Publishing branch." and p["state"] == "working", p
    assert moving["animation"] == "apv-turn", moving
    assert still["animation"] == "none" and still["p"]["stages"] == moving["p"]["stages"], still
    assert still["dot"] not in ("", "none", "normal"), still
    assert gone["state"] == "stopped" and ["push", "paused"] in gone["stages"] and gone["spinning"] == 0, gone
    assert gone["tryAgain"], gone
    assert [r["event"] for r in read_publication(RUN)].count("pushed") == 0


# Nothing on the Approve tab offers Reject and stop: not beside Approve, not after publication
# (where Request changes stays), not on a revision that ended and offers the candidate again, and
# Help says what remains. The server's route stays for compatibility: a rejection recorded through
# it reads, on the tab, as Rejected with its reason, and no Git action is offered.
def test_no_reject_and_stop_and_an_earlier_rejection_still_reads_rejected(ui, tmp_path):
    spawned = _capture(ui)
    rv = _revisions(ui, phase="failed")
    page = _open(ui, tmp_path)
    try:
        offered = page.js("""return {reject: !!document.getElementById('reject-stop'), buttons: [...document.querySelectorAll('#panel-approve button')].map(b => b.textContent),
          text: document.getElementById('panel-approve').innerText}""")
        help = page.js("""const h = HELP.find(x => x.id === 'approving'); return {q: h.q, a: h.a.join(' '), reject: HELP.some(x => x.id === 'reject-and-stop'),
          progress: (HELP.find(x => x.id === 'approval-progress') || {a: []}).a.join(' ')}""")
        # A revision that did not finish offers the candidate again: no Reject there either.
        page.js(f"""document.getElementById('request-changes').click();
          const t = document.getElementById('rc-feedback'); t.value = {FEEDBACK!r}; t.dispatchEvent(new Event('input'));
          document.getElementById('rc-submit').click();
          await until(() => document.querySelector('[data-part=revision-state][data-reopened=true]') && document.getElementById('approve'), 60000); return 1""")
        reopened = page.js("""return {reject: !!document.getElementById('reject-stop'), text: document.getElementById('panel-approve').innerText}""")
        # After publication: Request changes stays, Reject and stop is not there.
        _ready_to_approve(page)
        page.js("document.getElementById('approve').click(); return 1")
        assert _run_next(ui, spawned)[0] == 0
        _redraw(page)
        page.js(PUBLISHED)
        after = page.js("""await until(() => document.querySelector('[data-part=after-publication]'), 30000);
          return {reject: !!document.getElementById('reject-stop'), rc: !!document.querySelector('[data-part=after-publication] #request-changes'),
            text: document.getElementById('panel-approve').innerText}""")
        # A rejection in the run's record (an old run; the tab offers no way to record a new one).
        tip = ui["world"]["tip"]
        tree = git(ui["world"]["copy"], "rev-parse", f"{tip}^{{tree}}")
        pub._append(RUN, {"event": "rejected", "candidate_id": "candidate-a",
                          "candidate_commit": tip, "candidate_tree": tree,
                          "reason": "Not needed any more.", "request_id": "rj-old-1"})
        _redraw(page)
        rejected = page.js("""await until(() => document.querySelector('[data-part=rejected-line]'), 30000);
          await until(() => /Rejected/.test(document.querySelector('[data-part=run-headline]').innerText), 30000);
          return {line: document.querySelector('[data-part=rejected-line]').innerText, reason: document.querySelector('[data-part=rejected-reason]').innerText,
            head: document.querySelector('[data-part=run-headline]').innerText, approve: !!document.getElementById('approve'),
            rc: !!document.getElementById('request-changes'), reject: !!document.getElementById('reject-stop')}""")
        assert not page.errors, page.errors
    finally:
        ui["state"].spawn = subprocess.Popen
        page.close()
    assert len(rv.started) == 1
    for got in (offered, reopened, after):
        assert got["reject"] is False and "Reject" not in got["text"], got
    assert "Request changes" in offered["buttons"] and not any("Reject" in b for b in offered["buttons"]), offered
    assert after["rc"], after
    assert help["reject"] is False and "Reject and stop" not in help["a"] + help["q"], help
    assert "Rejected" in help["a"] and "Stop" in help["a"], help
    assert "Sending…" in help["progress"] and "Merged" in help["progress"], help
    assert rejected["line"].startswith("Rejected and stopped.") and rejected["reason"] == "Not needed any more.", rejected
    assert rejected["head"].startswith("Rejected") and not rejected["approve"] and not rejected["rc"], rejected
    assert rejected["reject"] is False, rejected
