# tests/ui/test_resume_budget_words.py
# Purpose: Checks that a run paused at its request limit says what may be used now apart from what approving a larger budget would allow, and that only the approval allows more.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The paused panel says two budgets apart. "Now": what is left of the task's authorization
# under the current limit, read from every ledger of the lineage when the page is shown (the
# most a resume without approval is given). "If you approve": the resume's own limit of more
# requests (twice the limit the run paused at, on top of what the task used). The plan box
# says no second limit. A resume without the approval keeps the current limit (or is refused
# above it), checked by the run itself (harness.cli._request_limit_setup), not by the page;
# "Approve the larger budget" is the one control that raises it, and no plain Resume button
# sits beside it. Requests reserved by calls not yet settled count; the count goes on across
# a resume and a restart; a paused run from an earlier build (pause words with counts, no
# request ledger) is said with what is known.
# The lineage: run "run-a" used 6 of 20 and was interrupted; its resume was given the 14 left
# and paused at that limit while another process of it (two reviewers) held part of it; the
# reviewers then settled (12 used by the resume, 18 by the task, 2 left). Real pipeline pause
# (tests/support/resume_chain_world.py); stand-in plan sessions and run starts. Synthetic
# records only; no provider is contacted. HASKAP_TEST_SHOTS names a directory for
# screenshots (labelled -standin).

from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from harness.models import Role
from harness.subscription import request_budget, request_ledger, request_limit
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.resume_chain_world import CALLS, CONFIG, World
from tests.support.shots import shots_folder

SHOTS = shots_folder("resume-budget-words")
FIRST, LIMIT, TASK = 6, 14, 20
# What the resume paused with, once the reviewers settled: its own 12, the task's 18.
RUN_USED, TASK_USED = 12, 18
# The words of the two budgets.
NOW = (f"{TASK - TASK_USED} requests remaining under the current limit ({TASK_USED} of this "
       f"task’s {TASK} used, {RUN_USED} by this run).")
PROPOSAL = (f"The limit increases to allow up to {2 * LIMIT} more requests for the resume "
            f"({TASK_USED + 2 * LIMIT} for this task in all; change…)")
# Wording the paused page must not use: a second limit beside the approval, and the run's
# count as what approving allows next to.
EARLIER = re.compile(r"pauses before sending past \d|Used \d+ of \d+ requests|Approving the "
                     r"larger budget allows")


# Writes one ledger line through a second Book on the run's ledger, as another process of
# the run does under the same file lock.
def _other_process(run_dir, rec: dict) -> None:
    with request_ledger.Book(run_dir).tx() as tx:
        tx.append(rec)


# Makes the lineage "<first>" (6 of 20, interrupted) and its resume "<paused>", which pauses
# at its limit of 14 while two reviewers of another process hold 6 settled and 8 reserved.
# With late=True the reviewer then settles 6 of its 8; with old_words the pause is written
# in an earlier build's words (counts in the sentence).
# Returns: the paused run's directory.
def _lineage(w, monkeypatch, first: str, paused: str, *, late: bool = True,
             old_words: bool = False):
    from tests.ui.test_request_counts_read_now import _earlier_words

    w.requests = FIRST
    w.run(first, calls=CALLS[:2], stop_after=1, limit=TASK)
    run_dir = w.runs / paused
    real, done = request_limit.before_send, []

    # Before the coordinator's call is sent: the reviewers' lines, then the real check.
    def before_send(send: str = "new"):
        if (request_limit.CALL.get() or {}).get("role") == Role.SYNTHESIZER.value and not done:
            done.append(True)
            sec = {"role": "security_reviewer", "round": 1, "stage": "review"}
            arch = {"role": "architecture_reviewer", "round": 1, "stage": "review"}
            _other_process(run_dir, {"op": "reserve", "id": "sec-1", "n": 6, "call": sec})
            _other_process(run_dir, {"op": "settle", "id": "sec-1", "spent": 6})
            _other_process(run_dir, {"op": "reserve", "id": "arch-1", "n": 8, "call": arch})
        return real(send)

    with monkeypatch.context() as m:
        m.setattr(request_limit, "before_send", before_send)
        if old_words:
            m.setattr(request_limit, "_limit_reached", _earlier_words)
        w.requests = 2
        got = w.run(paused, first, calls=CALLS[:2])
    assert isinstance(got["paused"], request_limit.ScopePaused) and got["paused"].reason == "limit"
    [lim] = [e for e in got["audit"] if e["event"] == "request_limit_set"]
    assert (lim["limit"], lim["lineage_used"]) == (LIMIT, FIRST), lim
    if late:
        _other_process(run_dir, {"op": "settle", "id": "arch-1", "spent": 6})
    return run_dir


# Runs the run's own request-limit setup (harness.cli._request_limit_setup, what `harness
# resume` and the page's resume child run) for a resume of `origin` with these flags.
# Returns: (why it is refused or "", the limit it set or None).
def _setup(w, origin: str, *, limit: int = 0, approve_larger: bool = False,
           approve_larger_budget: bool = False) -> tuple[str, dict | None]:
    from harness.cli import _request_limit_setup

    args = SimpleNamespace(config=str(CONFIG), request_limit=limit, approved_plan="",
                           approve_larger=approve_larger, approved_by="",
                           approve_larger_budget=approve_larger_budget)
    request_limit.reset()
    try:
        why = _request_limit_setup(args, w.config, None, None, origin)
    finally:
        request_limit.reset()
    return why, getattr(args, "request_limit_set", None)


# The flags a spawned `harness resume` argv carries, as _setup's keywords.
def _flags(argv: list[str]) -> dict:
    lim = argv[argv.index("--request-limit") + 1] if "--request-limit" in argv else 0
    return {"limit": int(lim), "approve_larger": "--approve-larger" in argv,
            "approve_larger_budget": "--approve-larger-budget" in argv}


# A signed-in UI server over world w; run starts are recorded in the returned list and
# replaced by a child that exits at once. Returns (base URL, session, spawned, stop, the
# server's state).
def _serve(w):
    from harness.config import load_config
    from harness.ui import server

    config = load_config(CONFIG).model_copy(update={"runs_root": w.runs})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=w.tmp / "tickets", port=0)
    spawned: list[list[str]] = []

    # Stand-in for the server's spawn: records the argv; the child exits at once.
    def spawn(argv, **kw):
        spawned.append(list(argv))
        return subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(2)"], **kw)

    srv.RequestHandlerClass.state.spawn = spawn
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    # Stops the server.
    def stop():
        srv.shutdown()
        srv.server_close()

    return base, signin.owner_session(base), spawned, stop, srv.RequestHandlerClass.state


# The values behind the two budgets are the ledgers' when read: the task was authorized 20,
# its runs used 18 (12 by the paused run, after the pause), so 2 are left and a resume
# without approval is given those 2; approving gives the resume 28 of its own, 46 for the
# task in all.
def test_the_current_budget_and_the_proposal_are_the_ledgers_when_read(tmp_path, monkeypatch):
    from harness.ui import reader, scope_view

    w = World(tmp_path / "w", monkeypatch)
    run_dir = _lineage(w, monkeypatch, "run-a", "run-limit")
    sc = scope_view.view(run_dir, "paused_scope")
    assert sc["task"] == {"authorized": TASK, "used": TASK_USED, "open": 0, "left": 2,
                          "runs": 2, "unknown": [], "unbounded": []}, sc["task"]
    assert (sc["used"], sc["limit"], sc["new_limit"], sc["total"]) == (
        RUN_USED, LIMIT, 2 * LIMIT, TASK_USED + 2 * LIMIT), sc
    assert reader.live_view(run_dir)["resume_scope"]["task"]["left"] == 2
    _why, plain = _setup(w, "run-limit")
    assert plain["limit"] == sc["task"]["left"] and not plain["approved_larger"], plain
    _why, larger = _setup(w, "run-limit", approve_larger=True)
    assert (larger["limit"], larger["lineage_used"]) == (sc["new_limit"], TASK_USED), larger
    assert larger["approved_larger"], larger


# Only the approval raises the limit, and the run checks it itself: a resume without it is
# given the current 2; a larger limit asked for without it is refused before anything is
# sent, even one within what a resume may be given without asking elsewhere (3, 4); the
# approval's flag alone gives nothing more; the approval with a limit set below its
# proposal gives that limit. The page's two controls send
# different requests: "Approve the larger budget" the approval (no limit of its own), "Keep
# it stopped" none at all; a plain resume asked for through the same API gets the current 2.
def test_a_resume_without_the_approval_keeps_the_current_limit(tmp_path, monkeypatch):
    w = World(tmp_path / "w", monkeypatch)
    _lineage(w, monkeypatch, "run-a", "run-limit")
    for asked in (3, 4, 2 * LIMIT):
        why, got = _setup(w, "run-limit", limit=asked)
        assert got is None and "needs your approval" in why, (asked, why)
    _why, lower = _setup(w, "run-limit", limit=10, approve_larger=True)
    assert (lower["limit"], lower["approved_larger"]) == (10, True), lower
    assert _setup(w, "run-limit", approve_larger_budget=True)[1]["limit"] == 2
    base, session, spawned, stop, state = _serve(w)
    try:
        status, plain, _ = signin.call(base, "/api/run/run-limit/resume", method="POST",
                                       body={"request_id": "r-plain"}, session=session)
        assert status == 200 and plain.get("started"), plain
        # The stand-in child has exited before the second request (else it is a duplicate).
        state.started[plain["run_id"]].process.wait(timeout=20)
        status, big, _ = signin.call(base, "/api/run/run-limit/resume", method="POST",
                                     body={"request_id": "r-big", "approve_larger": True},
                                     session=session)
    finally:
        stop()
    assert status == 200, big
    plain_argv, big_argv = spawned[0], spawned[-1]
    assert _flags(plain_argv) == {"limit": 0, "approve_larger": False,
                                  "approve_larger_budget": False}, plain_argv
    assert _flags(big_argv)["approve_larger"] and not _flags(big_argv)["limit"], big_argv
    assert _setup(w, "run-limit", **_flags(plain_argv))[1]["limit"] == 2
    assert _setup(w, "run-limit", **_flags(big_argv))[1]["limit"] == 2 * LIMIT


# A reservation not yet settled counts in "Now" at its grant: with the reviewer's 8 still
# held, the task used 20 of 20 and nothing is left, so a resume without approval does not
# start; the approval's total is on top of the 20.
def test_requests_reserved_and_not_settled_count_in_the_current_budget(tmp_path, monkeypatch):
    from harness.ui import scope_view

    w = World(tmp_path / "w", monkeypatch)
    run_dir = _lineage(w, monkeypatch, "run-a", "run-held", late=False)
    sc = scope_view.view(run_dir, "paused_scope")
    assert sc["task"] | {"unknown": None} == {"authorized": TASK, "used": TASK, "open": 8,
                                              "left": 0, "runs": 2, "unknown": None,
                                              "unbounded": []}, sc["task"]
    assert sc["total"] == TASK + 2 * LIMIT, sc
    why, got = _setup(w, "run-held")
    assert got is None and "no model requests left" in why, why


# The count goes on: the approved resume uses 2 of its 28, the task then used 20 of the 46
# it was authorized, so a later resume without approval is given 26, never a fresh limit.
# A restart reads every ledger again: the paused page still says 18 of 20, and what a resume
# would do (the preview, cached by the records) follows a request settled after it was
# first read, in the run itself or in an earlier run of its lineage.
def test_the_count_goes_on_across_a_resume_and_a_restart(tmp_path, monkeypatch):
    from harness.record import resume_needs
    from harness.ui import resume_words, scope_view

    w = World(tmp_path / "w", monkeypatch)
    run_dir = _lineage(w, monkeypatch, "run-a", "run-limit", late=False)
    before = resume_words.summary(run_dir, CONFIG)["plan"]["limit_default"]
    _other_process(run_dir, {"op": "settle", "id": "arch-1", "spent": 6})
    after = resume_words.summary(run_dir, CONFIG)["plan"]["limit_default"]
    assert (before, after) == (0, 2), (before, after)
    w.requests = 2
    got = w.run("run-next", "run-limit", calls=CALLS[1:2], approve_larger=True)
    assert got["paused"] is None, got
    task = request_budget.task_count(w.runs / "run-next")
    assert (task["authorized"], task["used"], task["left"]) == (
        TASK_USED + 2 * LIMIT, TASK_USED + 2, 2 * LIMIT - 2), task
    assert _setup(w, "run-next")[1]["limit"] == 2 * LIMIT - 2
    # A late settle in the earlier run (the paused one) reaches the next run's preview.
    said = resume_words.summary(w.runs / "run-next", CONFIG)["plan"]["lineage_used"]
    _other_process(run_dir, {"op": "reserve", "id": "late-1", "n": 4, "call": {}})
    _other_process(run_dir, {"op": "settle", "id": "late-1", "spent": 4})
    now = resume_words.summary(w.runs / "run-next", CONFIG)["plan"]["lineage_used"]
    assert (said, now) == (TASK_USED + 2, TASK_USED + 6), (said, now)
    _other_process(run_dir, {"op": "release", "id": "late-1"})
    # A restart: the process's caches gone, the ledgers read again.
    resume_words._CACHE.clear()
    resume_needs._CACHE.clear()
    request_limit.reset()
    for _ in range(2):
        sc = scope_view.view(run_dir, "paused_scope")
        assert (sc["task"]["used"], sc["task"]["left"], sc["used"]) == (TASK_USED, 2, RUN_USED)


# A plan whose finished calls could not be checked at all (here a saved team definition that
# does not compile against the run's records, so the identity check fails as a whole) has one
# take-up row with no role, marked as may be asked again: the plan box names no empty role
# ("()").
def test_a_take_up_row_with_no_role_names_no_one(tmp_path, monkeypatch):
    from harness.record import resume_needs
    from harness.ui import resume_words
    from harness.workflow import definition as wf
    from tests.support import graph_world

    w = World(tmp_path / "w", monkeypatch)
    run_dir = _lineage(w, monkeypatch, "run-a", "run-limit")
    wf.save(run_dir, graph_world.team())
    items = resume_needs.report(run_dir, CONFIG)["plan"]["items"]
    [row] = [it for it in items if it["decision"] == "take_up"]
    assert row["role"] is None and row["may_ask_again"].startswith("not checked"), row
    plan = resume_words.summary(run_dir, CONFIG)["plan"]
    assert plan["reused"] == 1 and plan["reused_roles"] == [], plan


# The page in Chrome: the paused run says "Now" and "If you approve" apart, the plan box says
# no second limit, there is no plain Resume beside the approval, a limit typed under
# "change…" is said with its total and sent only with the approval; a held reservation is
# counted and said; a paused run from an earlier build (pause words with counts, no request
# ledger) says what is known. Desktop and phone; on the phone the line keeps to the width.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_paused_page_says_the_two_budgets_apart_in_chrome(tmp_path, monkeypatch):
    from tests.support.browser import Page

    w = World(tmp_path / "w", monkeypatch)
    _lineage(w, monkeypatch, "run-a", "run-limit")
    _lineage(w, monkeypatch, "run-b", "run-held", late=False)
    old = _lineage(w, monkeypatch, "run-c", "run-old", old_words=True)
    (old / "request_ledger.jsonl").unlink()
    # A resume paused before a call outside its plan (the coordinator's model changed).
    w.requests = 2
    w.run("run-pa", stop_after=2)
    w.run("run-out", "run-pa", models={Role.SYNTHESIZER: "openai/gpt-5.6-luna"})
    from harness.ui import scope_view

    out_sc = scope_view.view(w.runs / "run-out", "paused_scope")
    assert out_sc["reason"] == "outside" and out_sc["task"]["runs"] == 2, out_sc
    base, session, spawned, stop, _state = _serve(w)
    panel = """const q = s => (document.querySelector(s) || {}).innerText || '';
      return {now: q('[data-part=resume-scope-now]'), line: q('#resume-request-limit [data-part=request-limit-line]'),
              hint: q('[data-part=resume-scope-why] ~ span.dim'), plan: q('[data-part=resume-plan]'),
              approve: q('[data-part=resume-approve-larger]'), keep: q('[data-part=resume-scope-reject]'),
              resume: !!document.querySelector('[data-part=resume-run], [data-part=resume-same]'),
              bold: q('[data-part=resume-scope-now] strong'),
              W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth,
              text: document.getElementById('thread').innerText}"""
    shown, typed = {}, None
    try:
        for size, (wd, ht) in {"desktop": (1440, 900), "phone": (390, 844)}.items():
            for run in ("run-limit", "run-held", "run-old"):
                page = Page(tmp_path / f"chrome-{size}-{run}", width=wd, height=ht)
                try:
                    signin.open_signed_in(page, base, f"/#run/{run}", session=session)
                    page.js("await until(() => document.querySelector('[data-part=resume-scope-now]')"
                            " && document.querySelector('[data-part=resume-plan]'), 30000);"
                            " await new Promise(r => setTimeout(r, 400)); return 1")
                    shown[(size, run)] = page.js(panel)
                    # The plan box with a worst case past the limit says no number for it.
                    shown[(size, run)]["worst"] = page.js(
                        "const pl = {reused: 0, reused_roles: [], to_make: [], per_role: [], uncertainty: [],"
                        " requests_low: 0, requests_high: 0, limit_default: 2, worst_case: 90};"
                        " return resumePlan(pl, 28).innerText")
                    if SHOTS.name:
                        page.js("const e = document.querySelector('[data-part=resume-scope-why]'),"
                                " c = document.getElementById('chat'); c.scrollTop +="
                                " e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8; return 1")
                        time.sleep(0.5)
                        page.shot(SHOTS / f"{run}-{size}-standin.png")
                    if (size, run) == ("desktop", "run-limit"):
                        signin.open_signed_in(page, base, "/#run/run-out", session=session)
                        page.js("await until(() => document.querySelector('[data-part=resume-scope-extra]'), 30000);"
                                " return 1")
                        shown["outside"] = page.js("return {extra: document.querySelector("
                                                   "'[data-part=resume-scope-extra]').innerText,"
                                                   " text: document.getElementById('thread').innerText}")
                        if SHOTS.name:
                            page.shot(SHOTS / f"run-out-{size}-standin.png")
                        signin.open_signed_in(page, base, "/#run/run-limit", session=session)
                        page.js("await until(() => document.querySelector('[data-part=request-limit-change]'), 30000);"
                                " return 1")
                        page.js("""document.querySelector('[data-part=request-limit-change]').click();
                          const n = document.getElementById('resume-request-limit-n'); n.value = '40';
                          n.dispatchEvent(new Event('input')); return 1""")
                        typed = page.js("return document.querySelector('#resume-request-limit "
                                        "[data-part=request-limit-line]').innerText")
                        if SHOTS.name:
                            page.shot(SHOTS / f"{run}-{size}-changed-standin.png")
                        page.js("document.querySelector('[data-part=resume-approve-larger]').click();"
                                " await until(() => !location.hash.includes('run-limit'), 20000); return 1")
                    assert page.errors == [], page.errors
                finally:
                    page.close()
    finally:
        stop()
    for size in ("desktop", "phone"):
        lim = shown[(size, "run-limit")]
        assert lim["now"] == NOW and lim["bold"] == "2 requests remaining under the current limit", lim
        assert lim["line"] == (PROPOSAL if size == "desktop" else
                               f"The limit increases to allow up to {2 * LIMIT} more requests "
                               "for the resume (change…)"), lim
        assert lim["approve"] == "Approve the larger budget" and lim["keep"] == "Keep it stopped"
        assert not lim["resume"], lim
        assert lim["hint"] == "Nothing more is sent until you approve. Finished work is reused."
        assert "pauses before sending past its request limit" in lim["worst"], lim["worst"]
        assert lim["scroll"] <= lim["W"], lim
        for run in ("run-limit", "run-held", "run-old"):
            assert not EARLIER.search(shown[(size, run)]["text"] + shown[(size, run)]["worst"]), (
                run, EARLIER.findall(shown[(size, run)]["text"]))
        held = shown[(size, "run-held")]
        assert held["now"] == ("No requests remaining under the current limit (20 of this task’s "
                               "20 used, 14 by this run, 8 reserved by calls not yet settled)."), held
        hist = shown[(size, "run-old")]
        assert hist["now"] == ("No requests remaining under the current limit (20 of this task’s "
                               "20 used, this run kept no count, so it counts at its limit of "
                               "14)."), hist
        assert "running now" not in hist["text"], hist
    # The outside-plan pause says the task's and this run's counts the same way.
    t = out_sc["task"]
    assert shown["outside"]["extra"].endswith(
        f"for the resume ({t['used']} of this task’s {t['authorized']} used, {out_sc['used']} "
        "by this run)"), shown["outside"]
    assert "used so far" not in shown["outside"]["text"], shown["outside"]
    assert typed == (f"The limit increases to allow up to 40 more requests for the resume (you "
                     f"set it, default {2 * LIMIT}; {TASK_USED + 40} for this task in all; "
                     "change…)"), typed
    argv = next(a for a in spawned if "run-limit" in a)
    assert _flags(argv) == {"limit": 40, "approve_larger": True,
                            "approve_larger_budget": True}, argv
    assert _setup(w, "run-limit", **_flags(argv))[1]["limit"] == 40
