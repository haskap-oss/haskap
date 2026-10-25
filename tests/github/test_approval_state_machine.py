# tests/github/test_approval_state_machine.py
# Purpose: Checks the approval and publication state machine of a run's candidate: Decline
#   and Request changes never send anything to GitHub, a run's older rejection still reads,
#   every journal reads as
#   one truthful state, a stale tab, a repeated click or a race cannot authorize outdated
#   content, and a revision of a published candidate reaches GitHub only through its own
#   authorization, as a fast-forward of the published branch.
# Used by: pytest (scripts/run_tests.py collects it).
# Worlds are synthetic (tests/support/github_world.py): a bare repository stands in for
#   GitHub's git side and FakeGitHub for its API, which records every request. "No GitHub
#   mutation" means no POST, PATCH, PUT or DELETE request reached the stand-in and the bare
#   repository's refs are unchanged (a git push changes them).

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from harness.github import auth as gh_auth
from harness.github import publish as pub
from harness.github import record, stages
from harness.github.client import GitHubClient
from harness.github.record import approval_state, publication_state, read_publication
from harness.record import events
from harness.runtime.git_ops import commit_all, create_worktree
from tests.support import audit_fixture as af
from tests.support.github_world import (
    FULL,
    TOKEN,
    _authorize,
    _execute,
    approve_body,
    get,
    git,
    make_world,
    post,
    reviewed,
    viewer_of,
)
from tests.support.probes import capture_diff

MUTATING = ("POST", "PATCH", "PUT", "DELETE")


# Returns: the requests that would change something on GitHub among fake's recorded calls.
def _mutations(fake) -> list:
    return [c for c in fake.calls if c[0] in MUTATING]


# Returns: every ref of the bare repository standing in for GitHub, with its commit.
def _refs(w) -> str:
    return git(w["bare"], "for-each-ref", "--format=%(refname) %(objectname)")


# Returns: a decision request naming the world's candidate as the Approve tab shows it,
#   overridden by kw.
def _named(w, **kw) -> dict:
    c = pub.candidate_of(w["run_dir"], w["where"])
    d = pub.candidate_diff(c)
    return {"candidate_id": c.candidate_id, "candidate_commit": d["tip"],
            "candidate_tree": d["tree"], **kw}


# Returns: the run's publication record.
def _journal(w) -> list[dict]:
    return read_publication(w["run_dir"].name)


# Returns: the time `seconds` ago, as the record stamps it.
def _ago(seconds: float) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat()


# Returns: records with each "ts_ago" (seconds) made a "ts" that long before now. The tables
#   below are built when the module is collected, which can be long before a test runs, so an
#   age is turned into a time only when the test reads it.
def _dated(records: list[dict]) -> list[dict]:
    return [{**{k: v for k, v in r.items() if k != "ts_ago"}, "ts": _ago(r["ts_ago"])}
            if "ts_ago" in r else r for r in records]


# --------------------------------------------------------------------------
# The reading: one truthful state per journal
# --------------------------------------------------------------------------

# Reproduces the reported fault: a journal holding only a decline (no authorization) read as
#   "in_progress" with the words "Opening the draft pull request".
def test_a_lone_decline_reads_as_awaiting_approval_not_publishing():
    pub_ = publication_state([{"ts": "2026-10-18T09:30:00+00:00", "event": "declined",
                               "operation": "open_pr", "reason": ""}])
    assert pub_["state"] == "none"
    assert "Opening" not in str(pub_.get("words") or "")
    assert pub_["approval"]["state"] == "awaiting_approval"
    assert "nothing was sent to GitHub" in pub_["approval"]["words"]


AUTH = {"event": "authorized", "auth_id": "a1", "operation": "open_pr", "draft": True}
PUSHED = {"event": "pushed", "auth_id": "a1", "repo": FULL, "branch": "haskap/x", "tip": "f" * 40}
OPENED = {"event": "pr_opened", "auth_id": "a1", "repo": FULL, "branch": "haskap/x", "number": 7,
          "url": "https://github.com/acme/widgets/pull/7", "draft": True}
CR = {"event": "changes_requested", "request_id": "r1", "feedback": "rename it", "revision": 2,
      "candidate_commit": "c" * 40, "candidate_tree": "t" * 40}

# Journal -> (publication state, approval state, a phrase its approval words hold), each read
#   with and without a held publish lock where the lock does not matter.
TABLE = [
    ("empty", [], False, "none", "awaiting_approval", "Awaiting your approval"),
    ("lone decline", [{"event": "declined", "operation": "open_pr"}], False, "none",
     "awaiting_approval", "You declined opening the pull request"),
    ("lone decline, lock", [{"event": "declined", "operation": "open_pr"}], True, "none",
     "awaiting_approval", "nothing was sent"),
    ("just authorized", [{**AUTH, "ts_ago": 1}], False, "in_progress", "approved",
     "Approved: opening the pull request"),
    ("authorized, publisher holds lock", [{**AUTH, "ts_ago": 1},
                                         {"event": "step", "auth_id": "a1", "step": "push"}],
     True, "in_progress", "publishing", "Opening the draft pull request"),
    ("authorized long ago, never started", [{**AUTH, "ts_ago": 120}], False, "failed",
     "failed", "stopped"),
    ("authorized then declined", [{**AUTH, "ts_ago": 1},
                                  {"event": "declined", "operation": "open_pr"}], False, "none",
     "awaiting_approval", "You declined"),
    ("authorized then declined, lock held by a refusing child",
     [{**AUTH, "ts_ago": 1}, {"event": "declined", "operation": "open_pr"}], True, "none",
     "awaiting_approval", "You declined"),
    ("failed after the push, then declined",
     [{**AUTH, "ts_ago": 300}, PUSHED,
      {"event": "failed", "auth_id": "a1", "kind": "pr_create_failed", "step": "open_pr"},
      {"event": "declined", "operation": "open_pr"}], False, "pushed", "published",
     "Pushed to branch haskap/x"),
    ("finished, then a merge declined",
     [{**AUTH, "ts_ago": 300}, PUSHED, OPENED, {"event": "declined", "operation": "merge_pr"}],
     False, "published", "published", "You declined merging the pull request"),
    ("declined, then authorized again", [{"event": "declined", "operation": "open_pr"},
                                         {**AUTH, "ts_ago": 1}], False, "in_progress",
     "approved", "Approved"),
    ("authorized, then changes requested", [{**AUTH, "ts_ago": 1}, CR], True, "none",
     "changes_requested", "Changes requested (Revision 1)"),
    ("lone change request", [CR], False, "none", "changes_requested",
     "The revision has not started yet"),
    ("change request, revision run recorded",
     [CR, {"event": "revision_started", "revision_run_id": "run-2", "revision": 2}], False,
     "none", "changes_requested", "in run run-2"),
    ("lone rejection", [{"event": "rejected", "request_id": "r9"}], False, "none", "rejected",
     "Rejected and stopped"),
    ("published, then rejected", [{**AUTH, "ts_ago": 300}, PUSHED, OPENED,
                                  {"event": "rejected", "request_id": "r9"}], False, "published",
     "rejected", "Draft pull request #7 opened on GitHub. It stays there"),
    ("published, then changes requested", [{**AUTH, "ts_ago": 300}, PUSHED, OPENED, CR],
     False, "published", "changes_requested", "It stays there"),
    ("git steps with no authorization (unsupported)", [{"event": "approved"}, PUSHED], True,
     "failed", "failed", "made by an unsupported development version"),
]


# Checks each journal of TABLE reads as its one state and words, and that no journal reads
#   "Opening ..." unless an open_pr is running or just authorized.
@pytest.mark.parametrize("name,records,lock,state,approval,phrase", TABLE,
                         ids=[t[0] for t in TABLE])
def test_every_journal_reads_as_one_truthful_state(name, records, lock, state, approval, phrase):
    records = _dated(records)
    got = publication_state(records, lock_present=lock)
    ap = approval_state(records, lock_present=lock)
    assert got["state"] == state, got
    assert ap["state"] == approval, ap
    assert phrase in ap["words"], ap["words"]
    said = f"{got.get('words') or ''} {ap['words']}"
    if "Opening" in said:
        assert ap["state"] in ("publishing", "approved") and ap["operation"] == "open_pr", \
            (name, said)
    assert ap["state"] in record.APPROVAL_STATES


# Checks working_words() never names an operation the record does not name.
def test_working_words_never_guess_an_operation():
    assert record.working_words({}) == "A Git operation is running…"
    assert record.working_words({"operation": "nonsense"}) == "A Git operation is running…"
    assert "Opening" not in publication_state([], lock_present=True)["words"]


# --------------------------------------------------------------------------
# Decline and Request changes send nothing
# --------------------------------------------------------------------------

# Test 1 (decline before publication), through the real server: the page's Decline records a
#   decline, sends nothing to GitHub, and every view reads the candidate as awaiting approval,
#   never as opening a pull request.
def test_decline_before_publication_sends_nothing_and_reads_truthfully(ui):
    w, before = ui["world"], _refs(ui["world"])
    status, d = post(ui, "/api/run/run-1/git/decline", {"operation": "open_pr",
                                                         "request_id": "d-1"})
    assert status == 200 and d["declined"] is True
    assert d["approval"]["state"] == "awaiting_approval"
    _s, again = post(ui, "/api/run/run-1/git/decline", {"operation": "open_pr",
                                                        "request_id": "d-1"})
    assert again["declined"] is True
    assert [r["event"] for r in _journal(w)] == ["declined"], "a repeated decline records once"
    live = get(ui, "/api/run/run-1/live")
    assert live["publication"]["state"] == "none"
    assert live["phase"]["phase"] != "working" and "Opening" not in live["phase"]["next"]
    st = get(ui, "/api/run/run-1/git/status")
    assert st["activity"] == "idle" and st["approval"]["state"] == "awaiting_approval"
    assert _mutations(ui["fake"]) == [] and _refs(w) == before


# Test 2 (decline while an approval is being prepared) and test 17 (an old authorization is
#   refused after changes are requested): an authorization recorded but not yet carried out is
#   ended by Request changes (or Decline); carrying it out then is refused before anything is
#   sent, and the same approval cannot be recorded again for this candidate.
@pytest.mark.parametrize("decision", ["request_changes", "decline"])
def test_a_decision_before_the_publisher_starts_ends_the_authorization(world, decision):
    w, before = world, _refs(world)
    a = _authorize(w)
    if decision == "request_changes":
        out = stages.request_changes(w["run_dir"], _named(w, feedback="Keep the +1 for empty "
                                                          "lists.", request_id="rc-1"),
                                     where=w["where"])
        assert out["record"]["invalidated"] == [a["auth_id"]]
    else:
        stages.decline(w["run_dir"].name, "open_pr")
    kind = {"decline": "declined"}.get(decision, "superseded")
    with pytest.raises(pub.PublishRefused) as refused:
        _execute(w, a)
    assert refused.value.kind == kind
    assert _mutations(w["fake"]) == [] and w["fake"].calls == [] and _refs(w) == before
    assert not any(r.get("event") == "step" for r in _journal(w)), "nothing was started"
    st = stages.status(w["run_dir"].name)
    assert st["activity"] == "idle" and st["failure"] is None
    assert st["authorizations"][0]["state"] == "ended"
    if decision != "decline":
        # The same approval again is refused: the candidate is no longer offered.
        with pytest.raises(pub.PublishRefused) as again:
            _authorize(w)
        assert again.value.kind == {"request_changes": "changes_requested"}.get(decision,
                                                                                 decision + "ed")
    assert _refs(w) == before


# Test 3 (approve and Request changes at once): the two race through real threads, many
#   times. Each time exactly one consistent outcome: either the change request came first and
#   nothing was published (the approval refused or its authorization ended and refused), or the
#   publisher held the lock first and the change request was refused as busy while the pull
#   request opened. The loser never causes a GitHub mutation.
def test_approve_and_request_changes_at_once_have_one_consistent_outcome(tmp_path):
    outcomes = set()
    for i in range(6):
        w = make_world(tmp_path / f"w{i}", run_id=f"run-race-{i}")
        req = _named(w, feedback="Rename total() to sum_all().", request_id=f"rc-{i}")
        before = _refs(w)
        start = threading.Barrier(2)
        got: dict = {}

        # Approves and carries out the approval, as the Approve tab and its publisher do.
        def approve(w=w, start=start, got=got):
            start.wait()
            try:
                a = _authorize(w)
                got["approve"] = _execute(w, a)["state"]
            except pub.PublishRefused as exc:
                got["approve"] = exc.kind

        # Requests changes from another tab.
        def change(w=w, start=start, got=got, req=req):
            start.wait()
            try:
                got["change"] = stages.request_changes(w["run_dir"], req,
                                                       where=w["where"])["record"]["event"]
            except pub.PublishRefused as exc:
                got["change"] = exc.kind

        ts = [threading.Thread(target=approve), threading.Thread(target=change)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(60)
        events_ = [r["event"] for r in _journal(w)]
        ap = approval_state(_journal(w))
        if got["change"] == "changes_requested":
            # The change request won: nothing reached GitHub.
            assert got["approve"] in ("changes_requested", "superseded"), got
            assert ap["state"] == "changes_requested"
            assert _mutations(w["fake"]) == [] and _refs(w) == before
            assert "pushed" not in events_ and "pr_opened" not in events_
        else:
            # The publisher won: the change request was refused, nothing recorded for it.
            assert got == {"approve": "published", "change": "busy"}, got
            assert "changes_requested" not in events_ and ap["state"] == "published"
            assert len(w["fake"].pulls) == 1
        outcomes.add((got["approve"], got["change"]))
    assert outcomes, "the race ran"


# Test 4 (a decision from a stale tab): a request naming another candidate, or made on a page
#   that read the record before it changed, is refused and records nothing.
def test_a_stale_tab_cannot_decide(world):
    w = world
    req = _named(w, feedback="More tests.", request_id="rc-stale")
    seq = approval_state(_journal(w))["seq"]
    stages.decline(w["run_dir"].name, "open_pr")          # another tab declined meanwhile
    with pytest.raises(pub.PublishRefused) as stale:
        stages.request_changes(w["run_dir"], {**req, "seen_seq": seq}, where=w["where"])
    assert stale.value.kind == "stale_view"
    with pytest.raises(pub.PublishRefused) as other:
        stages.request_changes(w["run_dir"], {**req, "candidate_commit": "0" * 40},
                               where=w["where"])
    assert other.value.kind == "candidate_changed"
    with pytest.raises(pub.PublishRefused) as tree:
        stages.request_changes(w["run_dir"], {**req, "candidate_tree": "1" * 40},
                               where=w["where"])
    assert tree.value.kind == "candidate_changed"
    with pytest.raises(pub.PublishRefused) as empty:
        stages.request_changes(w["run_dir"], {**req, "feedback": "  \n"}, where=w["where"])
    assert empty.value.kind == "input"
    assert [r["event"] for r in _journal(w)] == ["declined"]
    assert w["fake"].calls == []


# A FakeGitHub transport that holds the request opening a pull request until released: a
#   publication in progress at a known point (its branch pushed, its pull request not yet
#   open).
class _Held:
    # Wraps fake; nothing held yet.
    def __init__(self, fake):
        self.fake, self.reached, self.go = fake, threading.Event(), threading.Event()

    # Answers as fake does, after waiting for go when the request opens a pull request.
    def __call__(self, method, url, headers, body):
        if method == "POST" and url.endswith("/pulls"):
            self.reached.set()
            assert self.go.wait(60)
        return self.fake(method, url, headers, body)


# Test 5 (publication in progress): while the publisher runs, Decline and Request changes are
#   refused as busy with the state as it is, record nothing and cancel nothing; the
#   publication then finishes and reads as published.
def test_a_running_publication_is_never_claimed_declined_or_cancelled(world):
    w = world
    held = _Held(w["fake"])
    client = GitHubClient(TOKEN, api="https://api.test", transport=held)
    a = _authorize(w)
    done: dict = {}
    t = threading.Thread(target=lambda: done.update(state=_execute(w, a, client)["state"]))
    t.start()
    try:
        assert held.reached.wait(60), "the publisher reached the pull request step"
        assert record.lock_held(w["run_dir"].name)
        assert approval_state(_journal(w), lock_present=True)["state"] == "publishing"
        for act in (lambda: stages.decline(w["run_dir"].name, "open_pr"),
                    lambda: stages.request_changes(w["run_dir"], _named(
                        w, feedback="Stop.", request_id="rc-busy"), where=w["where"])):
            with pytest.raises(pub.PublishRefused) as busy:
                act()
            assert busy.value.kind == "busy"
            assert "Opening the draft pull request" in str(busy.value)
            assert "nothing was cancelled" in str(busy.value)
    finally:
        held.go.set()
        t.join(60)
    assert done["state"] == "published"
    assert not any(r["event"] in ("declined", "changes_requested", "rejected")
                   for r in _journal(w))
    assert len(w["fake"].pulls) == 1


# Test 6 (an old rejection after publication): a run whose record holds a rejection after its
#   pull request opened still reads as rejected, GitHub is left as it was, and nothing more can
#   be marked ready, merged or otherwise authorized for it.
def test_an_old_rejection_after_publication_reads_and_keeps_github_as_it_is(world):
    w = world
    assert _execute(w, _authorize(w))["state"] == "published"
    before, calls = _refs(w), len(_mutations(w["fake"]))
    pub._append(w["run_dir"].name, {"event": "rejected",
                                    **_named(w, reason="Not wanted.", request_id="rj-6")})
    assert approval_state(_journal(w))["state"] == "rejected"
    assert len(_mutations(w["fake"])) == calls and _refs(w) == before
    assert w["fake"].pulls[0]["state"] == "open"
    for op in ("mark_ready", "merge_pr"):
        with pytest.raises(pub.PublishRefused) as refused:
            stages.check_request(w["run_dir"], {
                "operation": op, "confirm": True, "repo": FULL, "pr_number": 1,
                "merge_method": "merge", "final_commit": stages.recorded_pr(
                    _journal(w))["head_sha"]}, where=w["where"], git_base=w["git_base"])
        assert refused.value.kind == "rejected"
    st = stages.plan(w["run_dir"], where=w["where"], client=w["client"],
                     git_base=w["git_base"])
    assert not any(x["enabled"] for x in st["actions"])
    assert len(_mutations(w["fake"])) == calls and _refs(w) == before


# Test 7 (repeated decisions): the same request_id again answers the same and records once;
#   a second change request for the same candidate (another id) is refused.
def test_repeated_decisions_are_idempotent(world):
    w = world
    req = _named(w, feedback="Add a test for an empty list.", request_id="rc-7")
    first = stages.request_changes(w["run_dir"], req, where=w["where"])
    again = stages.request_changes(w["run_dir"], req, where=w["where"])
    assert first["repeated"] is False and again["repeated"] is True
    assert again["record"] == first["record"]
    with pytest.raises(pub.PublishRefused) as other:
        stages.request_changes(w["run_dir"], {**req, "request_id": "rc-8"}, where=w["where"])
    assert other.value.kind == "already_requested"
    with pytest.raises(pub.PublishRefused) as reused:
        stages.request_changes(w["run_dir"], {**req, "feedback": "Something else."},
                               where=w["where"])
    assert reused.value.kind == "input"
    assert [r["event"] for r in _journal(w)] == ["changes_requested"]
    assert w["fake"].calls == []


# The change request route, through the real server: Request changes records
#   the feedback and starts the revision once (UIState.start_revision), a repeated submission
#   starts nothing again, the run's approval is refused afterwards, and nothing reaches GitHub.
def test_request_changes_route_records_once_and_starts_the_revision_once(ui):
    w, before = ui["world"], _refs(ui["world"])
    started = []
    ui["state"].start_revision = lambda run_id, rec, body=None: started.append(
        (run_id, rec["request_id"])) or {"started": True, "revision": rec["revision"]}
    body = {**_named(w), "feedback": "Rename total() to sum_all().\nKeep the tests.",
            "request_id": "rc-ui"}
    _s, first = post(ui, "/api/run/run-1/git/request-changes", body)
    _s, again = post(ui, "/api/run/run-1/git/request-changes", body)
    assert first["ok"] and first["revision_start"] == {"started": True, "revision": 2}
    assert again["ok"] and again["repeated"] and again["revision_start"]["started"] is False
    assert started == [("run-1", "rc-ui")]
    assert first["approval"]["state"] == "changes_requested"
    assert first["approval"]["revision"]["feedback"] == body["feedback"]
    a = ui["state"].git_authorize("run-1", approve_body(ui, "run-1", w["tip"]))[1]
    assert a["started"] is False and a["kind"] == "changes_requested"
    assert _mutations(ui["fake"]) == [] and _refs(w) == before


# --------------------------------------------------------------------------
# After publication: a revision is a separately authorized fast-forward
# --------------------------------------------------------------------------

# Builds the revision run run_id of world w's run (a new run, as a revision is): its working
#   copy branch holds the original change and one more (total() documented), reviewed and
#   gated like the original, its record naming the original run as its revision parent.
# Returns: the revision run's directory and its candidate commit.
def _revision_run(w, run_id="run-2"):
    copy, base = w["copy"], w["base_sha"]
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch=f"harness/{run_id}/def7654321", base_ref=base)
    git(wt.path, "config", "user.email", "t@t")
    git(wt.path, "config", "user.name", "t")
    (wt.path / "src").mkdir(exist_ok=True)
    (wt.path / "src" / "app.py").write_text(
        "def total(xs):\n    \"\"\"The sum of xs.\"\"\"\n    return sum(xs)\n")
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="revision")
    tip = git(copy, "rev-parse", wt.branch)
    run_dir = w["run_dir"].parent / run_id
    af.write(run_dir, af.run_start(objective="fix total"),
             events.RevisionStarted(parent_run_id=w["run_dir"].name, revision=2,
                                    request_id="rc-21", feedback="Document total().",
                                    baseline={"commit": w["tip"]}),
             events.WorkingCopy(path=str(copy), origin=str(w["clone"]), base_sha=base,
                                reused=True),
             events.Plan(tickets=[{"id": "T-1", "problem": "total() adds one",
                                   "definition_of_done": "total([1,2]) == 3"}], ticket_path=""),
             af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files)),
             af.verdict(branch=wt.branch, role="security_reviewer", reasoning="Correct."),
             reviewed(copy, tip),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "tests", "passed": True, "detail": "suite passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end())
    af.validated(run_dir)
    return run_dir, tip


# Test 21 (a published pull request receiving an authorized follow-up change): the original run
#   opened draft PR #1; changes were requested; the revision run is offered only Push revision,
#   which needs its own authorization, makes the revised commit on top of the published head
#   and pushes it as a fast-forward (no force push), so PR #1 shows it: no pull request opened
#   again, none closed, the original run offering nothing. A branch moved on GitHub since is
#   never overwritten.
def test_a_published_pull_request_takes_an_authorized_fast_forward_revision(world):
    w = world
    assert _execute(w, _authorize(w))["state"] == "published"
    f1 = stages.recorded_pr(_journal(w))["head_sha"]
    branch = f"haskap/{w['run_dir'].name}"
    stages.request_changes(w["run_dir"], _named(w, feedback="Document total().",
                                                request_id="rc-21"), where=w["where"])
    r2, tip2 = _revision_run(w)
    w2 = {**w, "run_dir": r2, "tip": tip2}
    # Not yet linked from the original: nothing to follow up.
    assert stages.follow_up_of(r2) is None
    assert stages.note_revision(w["run_dir"].name, revision_run_id="run-2")["repeated"] is False
    assert stages.note_revision(w["run_dir"].name, revision_run_id="run-2")["repeated"] is True
    with pytest.raises(pub.PublishRefused) as other:
        stages.note_revision(w["run_dir"].name, revision_run_id="run-3")
    assert other.value.kind == "already_revised"
    fu = stages.follow_up_of(r2)
    assert fu["branch"] == branch and fu["expected_remote_head"] == f1 and fu["pr_number"] == 1
    p = stages.plan(r2, where=w["where"], client=w["client"], git_base=w["git_base"])
    acts = {a["id"]: a for a in p["actions"]}
    assert acts["push_revision"]["enabled"] and acts["push_revision"]["head_branch"] == branch
    assert not acts["draft_pr"]["enabled"] and not acts["push_branch"]["enabled"]
    assert p["approval"]["follow_up"]["pr_number"] == 1
    assert "fast-forward" in p["approval"]["words"]
    # The original run offers nothing and refuses every approval.
    p1 = stages.plan(w["run_dir"], where=w["where"], client=w["client"], git_base=w["git_base"])
    assert p1["approval"]["state"] == "changes_requested"
    assert p1["approval"]["revision"]["run_id"] == "run-2"
    assert not any(a["enabled"] for a in p1["actions"])
    pulls = len(w["fake"].pulls)
    calls_before = len(_mutations(w["fake"]))
    # A new branch or pull request for the revision is refused.
    with pytest.raises(pub.PublishRefused) as again:
        _authorize(w2, head_branch="haskap/another")
    assert again.value.kind == "follow_up_required"
    tree2 = git(w["copy"], "rev-parse", f"{tip2}^{{tree}}")
    body = {"operation": "push_revision", "confirm": True, "repo": FULL, "base": "main",
            "head_branch": branch, "expected_remote_head": f1, "candidate_commit": tip2,
            "candidate_tree": tree2, "commit_message": "docs: say what total() returns",
            "pr_title": "", "pr_body": ""}
    with pytest.raises(pub.PublishRefused) as wrong:
        stages.authorize(r2, {**body, "expected_remote_head": w["base_sha"]}, where=w["where"],
                         git_base=w["git_base"], viewer=viewer_of(w["fake"]))
    assert wrong.value.kind == "approval_mismatch"
    a = stages.authorize(r2, body, where=w["where"], git_base=w["git_base"],
                         viewer=viewer_of(w["fake"]))
    assert "as a fast-forward (never a force push)" in a["sentence"]
    assert len(_mutations(w["fake"])) == calls_before, "authorizing sends nothing"
    stages.execute(r2, a["auth_id"], where=w["where"], token=TOKEN, client=w["client"],
                   git_base=w["git_base"])
    f2 = git(w["bare"], "rev-parse", f"refs/heads/{branch}")
    assert f2 == a["final_commit"] != f1
    assert git(w["bare"], "rev-parse", f"{f2}^") == f1, "a fast-forward of the published head"
    assert git(w["bare"], "rev-parse", f"{f2}^{{tree}}") == tree2
    assert len(w["fake"].pulls) == pulls == 1 and w["fake"].pulls[0]["state"] == "open"
    new = _mutations(w["fake"])[calls_before:]
    assert not any(m in ("PATCH", "DELETE", "PUT") or path.endswith("/pulls")
                   for m, path in new), new
    st = stages.status(r2.name, client=w["client"])
    assert st["pr"]["number"] == 1 and st["pr"]["head_sha"] == f2
    assert approval_state(_journal(w2))["state"] == "published"
    entries = record.journal_entries(_journal(w2))
    assert entries[-1]["step"] == "revision_pushed" and "#1" in entries[-1]["words"]


# Section 8: a revision is never pushed over a branch that moved on GitHub since it was
#   published; the refusal pushes nothing and overwrites nothing.
def test_a_revision_is_not_pushed_over_a_branch_that_moved(world, tmp_path):
    w = world
    assert _execute(w, _authorize(w))["state"] == "published"
    branch = f"haskap/{w['run_dir'].name}"
    stages.request_changes(w["run_dir"], _named(w, feedback="Document total().",
                                                request_id="rc-moved"), where=w["where"])
    r2, tip2 = _revision_run(w)
    stages.note_revision(w["run_dir"].name, revision_run_id="run-2")
    fu = stages.follow_up_of(r2)
    # Someone pushes to the branch on GitHub after the review.
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(w["bare"]), str(other))
    git(other, "config", "user.email", "o@o")
    git(other, "config", "user.name", "o")
    git(other, "checkout", "-q", branch)
    (other / "NOTE").write_text("theirs\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "theirs")
    git(other, "push", "-q", "origin", branch)
    moved = git(w["bare"], "rev-parse", f"refs/heads/{branch}")
    a = stages.authorize(r2, {
        "operation": "push_revision", "confirm": True, "repo": FULL, "base": "main",
        "head_branch": branch, "expected_remote_head": fu["expected_remote_head"],
        "candidate_commit": tip2, "candidate_tree": git(w["copy"], "rev-parse",
                                                        f"{tip2}^{{tree}}"),
        "commit_message": "docs: say what total() returns"}, where=w["where"],
        git_base=w["git_base"], viewer=viewer_of(w["fake"]))
    with pytest.raises(pub.PublishRefused) as refused:
        stages.execute(r2, a["auth_id"], where=w["where"], token=TOKEN, client=w["client"],
                       git_base=w["git_base"])
    assert refused.value.kind in ("head_moved", "branch_diverged")
    assert git(w["bare"], "rev-parse", f"refs/heads/{branch}") == moved
    assert len(w["fake"].pulls) == 1


# A publish child that is still running (its poll() answers None).
class _Running:
    pid = 1

    # Always None (running).
    def poll(self):
        return None


# Test 2 on the run page: an approval whose publisher child is still starting when Request
#   changes ends it is never shown as publishing ("Opening the draft pull request"): the child
#   can only refuse it.
def test_the_run_page_never_shows_publishing_for_an_ended_authorization(ui):
    w = ui["world"]
    gh_auth.save_token(TOKEN)  # connected: the commit's author is the account
    ui["state"].spawn = lambda argv, **kw: _Running()
    # The revision is under way (no revision loop runs in this test).
    ui["state"].start_revision = lambda run_id, rec, body=None: {"started": True}
    ui["state"].revision_view = lambda run_id: _lineage("revising", "rc-page")
    a = ui["state"].git_authorize("run-1", approve_body(ui, "run-1", w["tip"]))[1]
    assert a["started"] is True, a
    _s, out = post(ui, "/api/run/run-1/git/request-changes",
                   {**_named(w), "feedback": "Keep the +1.", "request_id": "rc-page"})
    assert out["ok"], out
    with ui["state"]._lock:
        ui["state"].publishing["run-1"] = _Running()
    live = get(ui, "/api/run/run-1/live")
    assert live["publication"]["approval"]["state"] == "changes_requested", a
    assert live["publication"]["state"] != "in_progress"
    assert live["phase"]["phase"] != "working"
    assert "Opening" not in live["phase"]["next"] and "Changes requested" in live["phase"]["next"]


# --------------------------------------------------------------------------
# A revision that ends without a candidate offers the original again
# --------------------------------------------------------------------------

# The revision's progress as UIState.revision_view reports it, for the change request CR.
def _lineage(phase, request_id="r1"):
    return {"revision": 2, "request_id": request_id, "phase": phase,
            "words": f"Revision 1 {phase}: the Task Planner's turn failed.",
            "recovery": "The candidate you reviewed is kept as it was."}


# Journal and revision phase -> (approval state, can approve, can request changes, a phrase
#   its words hold).
LINEAGE_TABLE = [
    ("failed", [{**AUTH, "ts_ago": 1}, CR], _lineage("failed"), "awaiting_approval",
     True, True, "did not finish: Revision 1 failed"),
    ("stopped", [CR], _lineage("stopped"), "awaiting_approval", True, True,
     "The candidate you reviewed is offered again"),
    ("needs_budget", [CR], _lineage("needs_budget"), "changes_requested", True, False,
     "approve the candidate you reviewed as it is"),
    ("revising", [CR], _lineage("revising"), "changes_requested", False, False,
     "Haskap is revising the candidate"),
    ("failed, another request's revision", [CR], _lineage("failed", "r0"),
     "changes_requested", False, False, "The revision has not started yet"),
    ("published, then the revision failed", [{**AUTH, "ts_ago": 300}, PUSHED, OPENED, CR],
     _lineage("failed"), "published", True, True,
     "Draft pull request #7 opened Revision 1 did not finish"),
    ("failed, then approved afresh", [CR, {**AUTH, "auth_id": "a2", "ts_ago": 1}],
     _lineage("failed"), "approved", False, True, "Approved: opening the pull request"),
]


# Checks each row of LINEAGE_TABLE: a revision that failed or stopped closes its change request
#   and offers the original again (with why the revision ended); one waiting for a budget keeps
#   it open and lets the original be approved; an authorization recorded before the
#   change request stays ended.
@pytest.mark.parametrize("name,records,lineage,state,approve,again,phrase",
                         LINEAGE_TABLE, ids=[t[0] for t in LINEAGE_TABLE])
def test_a_revision_that_ended_offers_the_original_again(name, records, lineage, state,
                                                         approve, again, phrase):
    records = _dated(records)
    ap = approval_state(records, lineage=lineage)
    assert ap["state"] == state, ap
    assert ap["can"] == {"approve": approve, "request_changes": again}, ap
    assert phrase in ap["words"].replace(". ", " ").replace(".", ""), ap["words"]
    a1 = next((r for r in records if r.get("event") == "authorized"
               and r["auth_id"] == "a1"), None)
    if a1 is not None and record.auth_outcome(records, a1) != "done":
        assert stages.invalid(records, a1)[0] == "superseded", "a1 stays ended"


# Server level: with the revision reported in each phase (UIState.revision_view), the Approve
#   tab's state, the run page and the decisions agree: failed or stopped offer the original
#   again (a fresh approval is recorded and started, a new change request is accepted, the
#   approval made before the change request stays refused); needs_budget keeps the request
#   open (a second one refused) but allows a fresh approval; revising
#   allows neither approval nor a second request.
@pytest.mark.parametrize("phase", ["failed", "stopped", "needs_budget", "revising"])
def test_the_server_follows_the_revision_phase(ui, phase):
    w, state, before = ui["world"], ui["state"], _refs(ui["world"])
    gh_auth.save_token(TOKEN)  # connected: the commit's author is the account
    state.spawn = lambda argv, **kw: _Running()
    old = state.git_authorize("run-1", approve_body(ui, "run-1", w["tip"]))[1]
    assert old["started"] is True
    with state._lock:
        state.publishing.pop("run-1", None)
    state.start_revision = lambda run_id, rec, body=None: {"started": True}
    _s, cr = post(ui, "/api/run/run-1/git/request-changes",
                  {**_named(w), "feedback": "Keep the +1.", "request_id": "rc-p"})
    assert cr["ok"], cr
    state.revision_view = lambda run_id: {**_lineage(phase, "rc-p")}
    st = get(ui, "/api/run/run-1/git/status")["approval"]
    live = get(ui, "/api/run/run-1/live")
    resumed = state.git_resume("run-1", {"auth_id": old["auth_id"]})[1]
    assert resumed["started"] is False and resumed["kind"] == "superseded"
    ended = phase in ("failed", "stopped")
    if ended:
        assert st["state"] == "awaiting_approval" and st["can"]["request_changes"]
        assert "did not finish" in st["words"] and live["phase"]["action"] == "approve"
        assert live["publication"]["approval"]["state"] == "awaiting_approval"
    else:
        assert st["state"] == "changes_requested"
        assert live["phase"]["phase"] == "finished" and live["phase"]["action"] == ""
    _s, again = post(ui, "/api/run/run-1/git/request-changes",
                     {**_named(w), "feedback": "Rename it too.", "request_id": "rc-q"})
    assert again["ok"] is ended, again
    if not ended:
        assert again["kind"] == "already_requested"
    else:
        # The new request is open (its own revision not reported yet): nothing to approve.
        state.revision_view = lambda run_id: None
        assert get(ui, "/api/run/run-1/git/status")["approval"]["state"] == "changes_requested"
        state.revision_view = lambda run_id: {**_lineage(phase, "rc-q")}
    fresh = state.git_authorize("run-1", approve_body(ui, "run-1", w["tip"]))[1]
    if phase == "revising":
        assert fresh["started"] is False and fresh["kind"] == "changes_requested"
    else:
        assert fresh["started"] is True and fresh["auth_id"] != old["auth_id"], fresh
    if phase == "needs_budget":
        with state._lock:
            state.publishing.pop("run-1", None)
    assert _mutations(ui["fake"]) == [] and _refs(w) == before


# The publish child refuses an authorization that a decision rules out whenever that decision
#   was recorded: here an authorization checked while nothing was decided is appended to the
#   record only after the decision (as a record written past the server's checks would be).
#   Changes requested whose revision has its revised candidate ready, or a rejected candidate:
#   execute() refuses before anything is made, pushed or opened. A revision that stopped
#   without a candidate leaves the original publishable (the control).
@pytest.mark.parametrize("decided", ["revised", "rejected", "revision_stopped"])
def test_the_publish_child_refuses_what_a_decision_rules_out_whenever_it_was_recorded(
        world, decided):
    w = world
    before = _refs(w)
    a = stages.check_request(w["run_dir"], approve_body({"world": w}, "run-1", w["tip"]),
                             where=w["where"], git_base=w["git_base"],
                             viewer=viewer_of(w["fake"]))
    if decided == "rejected":
        pub._append(w["run_dir"].name, {"event": "rejected",
                                        **_named(w, request_id="rj-1")})
    else:
        stages.request_changes(w["run_dir"], _named(w, feedback="Document total().",
                                                    request_id="rc-21"), where=w["where"])
        r2, _tip2 = _revision_run(w)
        if decided == "revision_stopped":
            # Its process ended without its outcome: no revised candidate.
            rows = (r2 / "audit.jsonl").read_text().splitlines()
            (r2 / "audit.jsonl").write_text("\n".join(
                x for x in rows if '"ticket_outcome"' not in x and '"run_end"' not in x) + "\n")
        stages.note_revision(w["run_dir"].name, revision_run_id="run-2")
    pub._append(w["run_dir"].name, {"event": "authorized", **a})
    if decided == "revision_stopped":
        assert _execute(w, a)["state"] == "published"
        assert len(w["fake"].pulls) == 1
        return
    with pytest.raises(pub.PublishRefused) as refused:
        _execute(w, a)
    assert refused.value.kind == ("changes_requested" if decided == "revised" else "rejected")
    if decided == "revised":
        assert "it is revised in run run-2" in str(refused.value), refused.value
    assert _mutations(w["fake"]) == [] and w["fake"].pulls == [] and _refs(w) == before
    assert not [r for r in _journal(w) if r.get("event") in ("commit_prepared", "pushed")]
