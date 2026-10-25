# tests/ui/test_request_counts_read_now.py
# Purpose: Checks that every view of a run's model-request count reads the run's request ledger when it is shown, never a count written at a pause.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_resume_budget_words.py (_earlier_words).
#
# A run that pauses at its request limit while other calls of it still run writes its
# pause (request_limit_paused, the checkpoint, role_ended, the span, the helper tree)
# before those calls settle their requests. Every view the page reads (the run's live
# view with its paused panel and Details, the Graph, the Context section and the
# Troubleshooting summary) gives the ledger's count when it is asked: the paused panel's
# "N of M used" and Details' "run N" agree, and no view says the pause's own count as if it were
# the run's (an earlier record's "8 used, 4 reserved by calls running now" is said without
# its counts). The records themselves stay as written. A resume continues the lineage's
# count (it never starts again at 0, and its limit's basis is the ledger's); a call
# stopped with a request in flight and a call whose process died count as the ledger
# settled them (at most, said apart, never made up); a ledger read again after a restart,
# a settle written twice and an archived copy of a run count once.
# The runs are made by the real pipeline pause (tests/support/resume_chain_world.py: real
# plan_role, request_limit and checkpoints; stand-in plan sessions). The calls that settle
# around the pause are another process of the run writing the same ledger
# (request_ledger.Book), as a concurrent reviewer's process does. Synthetic records only;
# no provider is contacted.

from __future__ import annotations

import json
import re
import shutil
import threading
import time

import pytest

from harness.models import Role
from harness.subscription import request_ledger, request_limit
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.resume_chain_world import CALLS, CONFIG, World

LIMIT = 14
# The live shape: the builder's 6, then the security reviewer's 2 settled and the design
# reviewer's reservation open when the run paused (8 used); the architecture reviewer then
# settles 2 and 2 more (12 in all).
BUILDER, AT_PAUSE, IN_ALL = 6, 8, 12
# What a view must not say: the count at the pause as the run's.
STALE = re.compile(r"\b8 used\b|\b8 of 14\b|reserved by calls running now")


# An earlier build's words for the limit reached: the counts at the pause in the sentence
# (the records the live instance holds were written so).
def _earlier_words(what: str = "turn") -> str:
    st = request_limit.STATE
    if st.reserved:
        return (f"nothing is left of this run's request limit of {st.limit} model requests "
                f"({st.used} used, {st.reserved} reserved by calls running now)")
    return f"this run used its request limit ({st.used} of {st.limit} model requests)"


# Writes one ledger line through a second Book on the run's ledger, as another process of
# the run (a reviewer running at the same time) does under the same file lock.
def _other_process(run_dir, rec: dict) -> None:
    with request_ledger.Book(run_dir).tx() as tx:
        tx.append(rec)


# Runs "run-limit" on the world: the research call reports BUILDER requests; before the
# next call is sent, two reviewers of another process take part of the limit (one settles
# 2, one holds a reservation of 6), so the run pauses at its limit with AT_PAUSE used.
# With late=True the second reviewer then settles 2 and makes one more turn of 2 after
# the pause was written. old_words writes the pause in an earlier build's words.
# Returns: the world and the run's directory.
def _paused(tmp_path, monkeypatch, *, old_words: bool, late: bool = True):
    w = World(tmp_path / "w", monkeypatch)
    w.requests = BUILDER
    run_dir = w.runs / "run-limit"
    if old_words:
        monkeypatch.setattr(request_limit, "_limit_reached", _earlier_words)
    real, done = request_limit.before_send, []

    # Before the second call is sent: the reviewers' lines, then the real check.
    def before_send(send: str = "new"):
        if (request_limit.CALL.get() or {}).get("role") == Role.SYNTHESIZER.value and not done:
            done.append(True)
            sec = {"role": "security_reviewer", "round": 1, "stage": "review"}
            arch = {"role": "architecture_reviewer", "round": 1, "stage": "review"}
            _other_process(run_dir, {"op": "reserve", "id": "sec-1", "n": 4, "call": sec})
            _other_process(run_dir, {"op": "settle", "id": "sec-1", "spent": 2})
            _other_process(run_dir, {"op": "reserve", "id": "arch-1", "n": 6, "call": arch})
        return real(send)

    monkeypatch.setattr(request_limit, "before_send", before_send)
    got = w.run("run-limit", calls=CALLS[:2], limit=LIMIT)
    assert isinstance(got["paused"], request_limit.ScopePaused), got
    assert got["paused"].reason == "limit"
    monkeypatch.setattr(request_limit, "before_send", real)
    if late:
        arch = {"role": "architecture_reviewer", "round": 1, "stage": "review"}
        _other_process(run_dir, {"op": "settle", "id": "arch-1", "spent": 2})
        _other_process(run_dir, {"op": "reserve", "id": "arch-2", "n": 4, "call": arch})
        _other_process(run_dir, {"op": "settle", "id": "arch-2", "spent": 2})
    return w, run_dir


# Every string in a JSON-shaped value, with its path.
def _strings(v, at: str = ""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _strings(x, f"{at}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _strings(x, f"{at}[{i}]")
    elif isinstance(v, str):
        yield at, v


# The strings of a page view that say a pause's own count as the run's.
def _stale(view) -> list[tuple[str, str]]:
    return [(at, s) for at, s in _strings(view) if STALE.search(s)]


# A signed-in UI server over world w; run starts are replaced by a child that exits at
# once. Returns the server's base URL, its session and a stop function.
def _serve(w):
    import subprocess
    import sys

    from harness.config import load_config
    from harness.ui import server

    config = load_config(CONFIG).model_copy(update={"runs_root": w.runs})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=w.tmp / "tickets", port=0)
    srv.RequestHandlerClass.state.spawn = lambda argv, **kw: subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.exit(2)"], **kw)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    # Stops the server.
    def stop():
        srv.shutdown()
        srv.server_close()

    return base, signin.owner_session(base), stop


# GETs path on the server and returns its JSON body, asserting status 200.
def _get(base: str, session: str, path: str) -> dict:
    status, body, _ = signin.call(base, path, session=session)
    assert status == 200, (path, status, body)
    return body


# The exact live shape: a pause written after 8 requests, 4 more settled after it. The
# records keep what was counted at the pause; every view the page reads says 12, the
# ledger's, in agreement (the paused panel, Details, the Graph, Context and
# Troubleshooting), and none says "8 used" or "reserved by calls running now".
def test_a_pause_written_after_8_with_4_settled_later_is_shown_as_12_everywhere(tmp_path,
                                                                               monkeypatch):
    w, run_dir = _paused(tmp_path, monkeypatch, old_words=True)
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    [rec] = [r for r in rows if r["event"] == "request_limit_paused"]
    # The record says what was counted at the pause, in the earlier words.
    assert (rec["used"], rec["reserved"], rec["limit"]) == (AT_PAUSE, 6, LIMIT), rec
    assert "(8 used, 6 reserved by calls running now)" in rec["detail"], rec
    from harness.record import checkpoints

    assert checkpoints.latest(run_dir)["content"]["used"] == AT_PAUSE
    c = request_ledger.consumed(run_dir)
    assert (c["requests"], c["settled"], c["open"], c["left"]) == (IN_ALL, IN_ALL, 0, 2), c
    base, session, stop = _serve(w)
    try:
        live = _get(base, session, "/api/run/run-limit/live")
        graph = _get(base, session, "/api/run/run-limit/graph")
        context = _get(base, session, "/api/run/run-limit/context")
        trouble = _get(base, session, "/api/run/run-limit/troubleshooting")
        report = _get(base, session, "/api/run/run-limit/report")
    finally:
        stop()
    sc, ru = live["resume_scope"], live["request_usage"]
    # One count, the ledger's, read now: the paused panel and Details agree.
    assert (sc["used"], sc["settled"], sc["open"], sc["left"], sc["limit"]) == (
        IN_ALL, IN_ALL, 0, 2, LIMIT), sc
    assert (ru["run"], ru["settled"], ru["left"], ru["limit"]) == (IN_ALL, IN_ALL, 2, LIMIT), ru
    # The pause's sentence keeps why, without the count it had at the pause.
    assert sc["detail"] == ("Paused before sending: this run's request limit of 14 model "
                            "requests had no room for another turn, with part of it reserved by "
                            "calls running then; Coordinator would need more."), sc["detail"]
    for name, view in (("live", live), ("graph", graph), ("context", context),
                       ("troubleshooting", trouble)):
        assert _stale(view) == [], (name, _stale(view))
    # The downloaded report keeps every record as it was written.
    assert any("(8 used, 6 reserved by calls running now)" in str(r.get("detail") or "")
               for r in report["audit_records"])


# A pause written in this build's words carries no count at all, and the views give the
# ledger's: the same agreement as for an earlier record.
def test_a_pause_in_this_builds_words_has_no_count_and_the_views_agree(tmp_path, monkeypatch):
    _w, run_dir = _paused(tmp_path, monkeypatch, old_words=False)
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    said = [r.get("detail") or "" for r in rows if r.get("detail")]
    [rec] = [r for r in rows if r["event"] == "request_limit_paused"]
    assert (rec["used"], rec["reserved"]) == (AT_PAUSE, 6), rec
    assert rec["detail"] in said and all(
        "8 used" not in s and "running now" not in s for s in said), said
    from harness.ui import reader, scope_view

    live = reader.live_view(run_dir)
    assert scope_view.view(run_dir, "paused_scope")["used"] == IN_ALL
    assert live["resume_scope"]["used"] == live["request_usage"]["run"] == IN_ALL
    assert _stale(live) == []


# While the other reviewer still holds its reservation (before it settles), the views give
# used and reserved apart, from the ledger, and "left" is what neither holds.
def test_requests_reserved_by_a_call_still_running_are_counted_apart(tmp_path, monkeypatch):
    _w, run_dir = _paused(tmp_path, monkeypatch, old_words=True, late=False)
    from harness.ui import reader

    live = reader.live_view(run_dir)
    sc, ru = live["resume_scope"], live["request_usage"]
    assert (sc["used"], sc["settled"], sc["open"], sc["left"]) == (AT_PAUSE + 6, AT_PAUSE, 6, 0)
    assert (ru["run"], ru["settled"], ru["conservative"]["open"]) == (AT_PAUSE + 6, AT_PAUSE, 6)
    assert _stale(live) == []


# A resume continues the lineage's count: its limit's basis is what the ledgers hold (12,
# with what settled after the pause), its own count starts at what it sent, the whole
# task's is the sum, and the paused run's page still says 12.
def test_a_resume_continues_the_lineages_count_and_never_starts_again(tmp_path, monkeypatch):
    w, run_dir = _paused(tmp_path, monkeypatch, old_words=True)
    w.requests = 2
    got = w.run("run-next", "run-limit", calls=CALLS[1:2], approve_larger=True)
    assert got["paused"] is None, got
    rows = [json.loads(x) for x in (w.runs / "run-next" / "audit.jsonl").read_text().splitlines()]
    [lim] = [r for r in rows if r["event"] == "request_limit_set"]
    # Approving at the limit: twice the limit it paused at; what the lineage used is the
    # ledgers', not the count at the pause.
    assert (lim["limit"], lim["lineage_used"]) == (2 * LIMIT, IN_ALL), lim
    from harness.ui import reader

    nxt = reader.live_view(w.runs / "run-next")["request_usage"]
    assert (nxt["run"], nxt["limit"]) == (2, 2 * LIMIT), nxt
    assert nxt["lineage"] == {"runs": 2, "requests": IN_ALL + 2, "confirmed": IN_ALL + 2,
                              "unknown": []}, nxt
    assert request_ledger.lineage_used(w.runs / "run-next")["requests"] == IN_ALL + 2
    assert reader.live_view(run_dir)["resume_scope"]["used"] == IN_ALL


# The architecture reviewer is stopped with a request possibly in flight (it reported 2, Haskap
# counts 3) and a later turn's process dies before it settles (its reservation of 2 counts
# at its grant): the views count what the ledger settled, the conservative part said
# apart, and never more or less.
def test_a_stopped_call_and_a_dead_process_count_as_the_ledger_settled_them(tmp_path,
                                                                           monkeypatch):
    _w, run_dir = _paused(tmp_path, monkeypatch, old_words=True, late=False)
    _other_process(run_dir, {"op": "settle", "id": "arch-1", "spent": 3, "reported": 2})
    arch = {"role": "architecture_reviewer", "round": 1, "stage": "review"}
    _other_process(run_dir, {"op": "reserve", "id": "arch-2", "n": 2, "call": arch})
    from harness.ui import reader

    live = reader.live_view(run_dir)
    sc, ru = live["resume_scope"], live["request_usage"]
    assert (sc["used"], sc["settled"], sc["open"], sc["left"]) == (13, 11, 2, 1), sc
    assert (ru["run"], ru["confirmed"]) == (13, 10), ru
    assert ru["conservative"] == {"open": 2, "unreported": 0, "stopped": 1}, ru
    assert _stale(live) == []


# A restart reads the ledger again: a new Book, the run's process attaching again, a
# settle and a reservation written twice (a retry after recovery) and the run's archived
# copy beside it all count each request once; the views keep saying 12.
def test_a_restart_rereads_the_ledger_and_counts_each_request_once(tmp_path, monkeypatch):
    w, run_dir = _paused(tmp_path, monkeypatch, old_words=True)
    request_limit.attach(run_dir)
    request_limit.attach(run_dir)
    assert request_limit.used() == IN_ALL and request_limit.left() == 2
    request_limit.reset()
    arch = {"role": "architecture_reviewer", "round": 1, "stage": "review"}
    _other_process(run_dir, {"op": "reserve", "id": "arch-2", "n": 4, "call": arch})
    _other_process(run_dir, {"op": "settle", "id": "arch-2", "spent": 2})
    _other_process(run_dir, {"op": "settle", "id": "sec-1", "spent": 2})
    assert request_ledger.read(run_dir).spent == IN_ALL
    assert request_ledger.consumed(run_dir)["requests"] == IN_ALL
    # Archived beside the runs folder: the lineage walk takes each run once.
    from harness.record import lineage

    archive = w.tmp / "runs-archive"
    archive.mkdir()
    shutil.copytree(run_dir, archive / "run-limit")
    lineage.register(w.runs, archive)
    w.requests = 2
    w.run("run-next", "run-limit", calls=CALLS[1:2], approve_larger=True)
    assert request_ledger.lineage_used(w.runs / "run-next")["requests"] == IN_ALL + 2
    from harness.ui import reader

    for _ in range(2):
        live = reader.live_view(run_dir)
        assert live["resume_scope"]["used"] == live["request_usage"]["run"] == IN_ALL


# An ordinary run (no pause): the count the page gives is the ledger's and the runtimes'.
def test_an_ordinary_run_shows_the_ledgers_count(tmp_path, monkeypatch):
    w = World(tmp_path / "w", monkeypatch)
    got = w.run("run-plain", calls=CALLS[:2], limit=40)
    assert got["paused"] is None
    from harness.ui import reader

    live = reader.live_view(w.runs / "run-plain")
    ru = live["request_usage"]
    assert live["resume_scope"] is None
    assert (ru["run"], ru["settled"], ru["left"], ru["limit"]) == (4, 4, 36, 40), ru
    assert ru["run"] == sum(e["requests"] for e in got["audit"] if e["event"] == "plan_call")


# A loop's request count in the Context section is its ledger lines' when the page asks
# (the count its own guard reads), not the one its state saved last: a call that settled
# after the last save is in it. A run with no ledger keeps the state's count.
def test_a_loops_request_count_is_its_ledger_lines_when_read(tmp_path):
    from harness.loop import state as loop_state
    from harness.ui import context_view
    from tests.ui.test_loop_handoff_ui import composed_run

    run_dir = composed_run(tmp_path / "runs")
    saved = loop_state.latest(run_dir)
    assert (saved["workflow"]["phase_index"], saved["bounds"]["used"]["requests"]) == (1, 3)
    bounds = context_view.view(run_dir)["run"]["workflow"]["bounds"]
    assert bounds["used"]["requests"] == 3, bounds
    note = {"role": "builder", "round": 3, "loop": 1, "op": "build"}
    _other_process(run_dir, {"op": "limit", "limit": 500})
    for rid, n in (("b-1", 3), ("b-2", 2)):
        _other_process(run_dir, {"op": "reserve", "id": rid, "n": n, "call": note})
        _other_process(run_dir, {"op": "settle", "id": rid, "spent": n})
    # Another loop's lines are not this loop's.
    _other_process(run_dir, {"op": "take", "id": "t-0", "n": 1, "call": {"loop": 0}})
    bounds = context_view.view(run_dir)["run"]["workflow"]["bounds"]
    assert bounds["used"]["requests"] == 5, bounds
    assert request_ledger.lineage_usage(run_dir, loop=1) == 5


# The earlier records' three count-bearing pause sentences are said without their counts,
# in the words a pause writes now; anything else is unchanged, and saying it twice changes
# nothing.
@pytest.mark.parametrize("old,now", [
    (("Paused: nothing is left of this run's request limit of 14 model requests (8 used, 4 "
      "reserved by calls running now); the agent's work so far is saved."),
     ("Paused: this run's request limit of 14 model requests had no room for another turn, "
      "with part of it reserved by calls running then; the agent's work so far is saved.")),
    ("Paused before sending: this run used its request limit (40 of 40 model requests).",
     "Paused before sending: this run used its request limit of 40 model requests."),
    (("Paused before sending: this run has 2 of its 14 model requests left, and they are held "
      "back: on this connection a turn can send up to 2 past its bound before Haskap's stop "
      "lands."),
     ("Paused before sending: what was left of this run's request limit of 14 model requests "
      "was held back: on this connection a turn can send up to 2 past its bound before "
      "Haskap's stop lands.")),
    ("Builder used all 6 requests on Kimi for Coding without finishing",
     "Builder used all 6 requests on Kimi for Coding without finishing"),
])
def test_an_earlier_records_pause_counts_are_taken_out(old, now):
    from harness.ui import pause_words

    assert request_limit.timeless(old) == now
    assert request_limit.timeless(now) == now
    assert pause_words.timeless({"a": [old, {"b": (old,)}], "n": 8}) == {
        "a": [now, {"b": (now,)}], "n": 8}


# In Chrome: the paused run's panel says the ledger's 12 ("2 requests remaining under the
# current limit (12 of 14 used)." and approving's total of 40), Details says "run 12", and
# no text on the page says 8 used.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_paused_page_says_the_ledgers_count_in_chrome(tmp_path, monkeypatch):
    from tests.support.browser import Page

    w, run_dir = _paused(tmp_path, monkeypatch, old_words=True)
    # A saved team, so the header has its Usage details (tests/ui/test_usage_display_ui.py).
    from harness.workflow import definition as wf
    from tests.support import graph_world

    wf.save(run_dir, graph_world.team())
    base, session, stop = _serve(w)
    page = Page(tmp_path / f"chrome-{time.monotonic_ns()}", width=1280, height=1000)
    try:
        signin.open_signed_in(page, base, "/#run/run-limit", session=session)
        page.js("await until(() => document.querySelector('[data-part=resume-scope-now]'), 30000);"
                " return 1")
        shown = page.js("""const q = s => (document.querySelector(s) || {}).innerText || '';
            return {line: q('#resume-request-limit [data-part=request-limit-line]'),
                    now: q('[data-part=resume-scope-now]'), why: q('[data-part=resume-scope-why]')}""")
        usage = page.js("""document.getElementById('billing-details').click();
            await until(() => document.querySelector('[data-part=request-usage]'), 15000);
            return document.querySelector('[data-part=request-usage]').textContent""", timeout=30)
        text = page.js("return document.body.innerText")
        assert page.errors == [], page.errors
    finally:
        page.close()
        stop()
    assert shown["now"] == (f"{LIMIT - IN_ALL} requests remaining under the current limit "
                            f"({IN_ALL} of {LIMIT} used)."), shown
    assert shown["line"].startswith(f"The limit increases to allow up to {2 * LIMIT} more "
                                    f"requests for the resume ({IN_ALL + 2 * LIMIT} for this "
                                    "task in all"), shown
    assert "had no room for another turn" in shown["why"], shown
    assert usage.startswith(f"run {IN_ALL} (the run’s limit: {LIMIT})."), usage
    assert not STALE.search(text), STALE.findall(text)
