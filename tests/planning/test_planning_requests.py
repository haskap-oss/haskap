# tests/planning/test_planning_requests.py
# Purpose: Checks that the Task Planner's model requests are counted, durably, against a bounded
#   allowance per conversation, and that a run started from the conversation records that count.
# Used by: pytest (scripts/run_tests.py collects it).
# A planner turn is taken before any run exists, so a run's limit cannot hold it: each conversation
# has a request ledger of its own, in a run's format and counted by the same code
# (harness.subscription.planning_requests, request_ledger, request_limit). Each planner turn, on a
# plan or an API model, is written down before it is sent and counted once, including its
# transient retries, a retried message, a move to a backup model and the helper's searches. A turn
# interrupted or killed counts what it was given. At the allowance the conversation pauses before
# sending and says so; "Approve the larger budget" doubles the limit (recorded as the person's) and
# retries the saved message, "Keep it stopped" sends nothing. The count survives a restart and holds
# with processes racing on it. A run started from the conversation records what planning used,
# apart from its own count. The turn writes its ledger through its sandbox's view, and a run
# reads it there. Stand-ins (tests/support/resume_chain_world.py's plan session, the Kimi API
# stand-in, the helper search's session stand-in) and synthetic records; the last test drives the
# real UI with sandboxed turns on the plan's runtime.

from __future__ import annotations

import asyncio
import json
import signal
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.decide import spec_session
from harness.subscription import planning_requests, request_ledger, request_limit
from tests.support import team_world as tw
from tests.support.resume_chain_world import CONFIG, World

ROOT = Path(__file__).resolve().parents[2]
CHATGPT = tw.sel("chatgpt", "openai/gpt-5.6-terra")


# Resets the process's request limit state before and after every test in this module (autouse).
@pytest.fixture(autouse=True)
def _fresh_limit():
    request_limit.reset()
    yield
    request_limit.reset()


# Sets the conversation allowance to n model requests, through the environment the supervisor
# hands a sandboxed turn (request_settings.ENV), and checks the default reads it.
def _allowance(monkeypatch, n: int) -> None:
    from harness.runtime import request_settings

    # Settings → Execution, as the supervisor hands it to a sandboxed turn.
    monkeypatch.setenv(request_settings.ENV, json.dumps({"planning": n}))
    assert planning_requests.default_allowance() == n


# Creates and saves a "fix total" conversation whose planner runs on the given chain (the ChatGPT
# plan by default).
# Returns: (the session, the tickets folder).
def _conversation(tmp_path: Path, chain=(CHATGPT,)) -> tuple[spec_session.Session, Path]:
    tickets = tmp_path / "tickets"
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="fix total",
        planner={"model": chain[0]["model"], "route": chain[0]["route"], "chain": list(chain),
                 "allowance_usd": 0.5})
    spec_session.append(s, "human", "fix total")
    spec_session.save(s, tickets)
    return s, tickets


# Takes one conversation turn as `harness spec-turn` does: the real `metered_run` and `advance`
# and the plan path's reservation, with the plan's session the world's stand-in.
# Returns: The session after the turn.
def _turn(w: World, s, tickets: Path, run_id: str):
    # Advances the session by one planner turn under the metered run.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=w.config, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    return asyncio.run(spec_mod.metered_run(session=s, run_id=run_id, config=w.config,
                                            config_path=CONFIG, tickets_root=tickets,
                                            drive=drive))


# Returns: The records of the conversation's request ledger, in order.
def _lines(tickets: Path, sid: str) -> list[dict]:
    p = planning_requests.folder(tickets, sid) / request_ledger.FILE
    return [json.loads(x) for x in p.read_text().splitlines()]


# Appends the person's answer to the conversation and saves it.
def _answer(s, tickets: Path, text: str = "No pages; raise ValueError.") -> None:
    spec_session.append(s, "human", text)
    spec_session.save(s, tickets)


# Provides a resume_chain_world World with the ChatGPT plan and Claude subscription connected,
# whose stand-in planner asks "Which file?" every turn.
@pytest.fixture
def world(tmp_path, monkeypatch):
    from harness.agents.schemas import SpecOut
    from harness.subscription import schema
    from tests.support.claude_standin import minimal
    from tests.support.planner_world import connected

    connected(monkeypatch, "chatgpt", "claude-code")
    w = World(tmp_path, monkeypatch)
    # The Task Planner asks a question each turn.
    w.answers = {"reply": {**minimal(schema.strict(SpecOut)), "refusal": "", "ready": False,
                           "reply": "Which file?"}}
    return w


# ------------------------------------------------------------------ every planner request counts

# Each plan turn's reservation is on disk before dispatch; the conversation's ledger writes its
# limit once, settles 3 and 5 requests, and no turn's run folder holds a ledger of its own.
def test_planner_turns_on_a_plan_are_written_down_before_sending_and_counted_once(
        world, tmp_path, monkeypatch):
    _allowance(monkeypatch, 40)
    s, tickets = _conversation(tmp_path)
    seen: list[list[str]] = []
    from tests.support import resume_chain_world as rcw

    real = rcw.Session.turn

    # Records the ledger's ops at dispatch, then runs the stand-in turn.
    def looking(self, **kw):
        # At dispatch the turn's reservation is already on disk.
        seen.append([r["op"] for r in _lines(tickets, s.session_id)])
        return real(self, **kw)

    monkeypatch.setattr(rcw.Session, "turn", looking)
    world.requests = 3
    s = _turn(world, s, tickets, "run-spec-1")
    assert s.awaiting_human
    _answer(s, tickets)
    world.requests = 5
    s = _turn(world, s, tickets, "run-spec-2")
    assert seen[0] == ["limit", "reserve"] and seen[1][-1] == "reserve"
    u = planning_requests.usage(tickets, s.session_id)
    assert (u["used"], u["limit"], u["left"], u["open"]) == (8, 40, 32, 0)
    lines = _lines(tickets, s.session_id)
    assert [r["op"] for r in lines].count("limit") == 1, "the allowance is written once"
    assert lines[0]["kind"] == "planning" and lines[0]["session_id"] == s.session_id
    assert [r["spent"] for r in lines if r["op"] == "settle"] == [3, 5]
    # Each turn's own run folder holds no request ledger of its own: the
    # conversation's is the one count.
    assert not (world.runs / "run-spec-1" / request_ledger.FILE).exists()


# A transient retry of a turn, the person's retry of a saved message, and a move to the saved backup
# at the primary's limit all count every request in the conversation's ledger.
def test_a_transient_retry_a_retried_message_and_a_backup_model_all_count(
        world, tmp_path, monkeypatch):
    from harness.subscription import classify, plan_role
    from tests.support import resume_chain_world as rcw

    _allowance(monkeypatch, 60)
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.0, 0.0))
    real = rcw.Session.turn
    calls: list[int] = []

    # Fails the first call as an overloaded outage (3 requests), then answers.
    def flaky(self, **kw):
        calls.append(kw["max_requests"])
        if len(calls) == 1:     # overloaded: the plan path retries the turn
            return {"status": "failed", "text": "", "usage": {}, "requests": 3,
                    "failure": classify.Failure(classify.OUTAGE, "overloaded",
                                                code="overloaded").view(), "runtime": {}}
        return real(self, **kw)

    monkeypatch.setattr(rcw.Session, "turn", flaky)
    s, tickets = _conversation(tmp_path, chain=(CHATGPT, tw.sel("claude-code",
                                                                 "anthropic/claude-sonnet-5")))
    world.requests = 2
    s = _turn(world, s, tickets, "run-spec-r1")
    assert len(calls) == 2
    assert planning_requests.usage(tickets, s.session_id)["used"] == 3 + 2
    # The person's Retry this saved message: a new turn, counted again.
    s.turns.pop()
    spec_session.save(s, tickets)
    s = _turn(world, s, tickets, "run-spec-r2")
    assert planning_requests.usage(tickets, s.session_id)["used"] == 3 + 2 + 2
    # The primary at its limit: the turn moves to the saved backup, and both
    # attempts' requests are the conversation's.
    _answer(s, tickets)
    n = len(calls)

    # Fails the next call as the primary's usage limit (1 request), then answers on the backup.
    def limited_then_backup(self, **kw):
        calls.append(kw["max_requests"])
        if len(calls) == n + 1:
            f = classify.Failure(classify.EXHAUSTED, "stand-in", 429, "usageLimitExceeded", None)
            return {"status": "failed", "text": "", "usage": {}, "requests": 1,
                    "failure": f.view(), "runtime": {}}
        return real(self, **kw)

    monkeypatch.setattr(rcw.Session, "turn", limited_then_backup)
    monkeypatch.setattr(plan_role, "_gates", {})
    s = _turn(world, s, tickets, "run-spec-r3")
    assert len(calls) == n + 2, "the backup was asked"
    assert planning_requests.usage(tickets, s.session_id)["used"] == 3 + 2 + 2 + 1 + 2


# A turn whose runtime raises settles its whole grant as spent and unreported.
def test_a_turn_that_raises_counts_what_it_was_given(world, tmp_path, monkeypatch):
    from tests.support import resume_chain_world as rcw

    _allowance(monkeypatch, 30)

    # Raises as a runtime that went away mid-turn.
    def broken(self, **kw):
        raise ConnectionResetError("the runtime went away mid-turn")

    monkeypatch.setattr(rcw.Session, "turn", broken)
    s, tickets = _conversation(tmp_path)
    with pytest.raises(BaseException):  # noqa: B017 - whatever the turn raises
        _turn(world, s, tickets, "run-spec-x")
    lines = _lines(tickets, s.session_id)
    granted = next(r for r in lines if r["op"] == "reserve")["n"]
    settle = next(r for r in lines if r["op"] == "settle")
    assert settle["unreported"] is True and settle["spent"] == granted > 0
    u = planning_requests.usage(tickets, s.session_id)
    assert u["used"] == granted and u["unreported"] == granted


# A Task Planner on an API model (the Kimi Platform stand-in): the egress proxy takes one count in
# the conversation's ledger for each request it forwards, litellm's own included.
def test_an_api_planner_s_requests_are_counted_as_its_proxy_forwards_them(
        tmp_path, config, monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.planning.test_task_planner import SETUP, TICKET
    from tests.support import kimi_standin
    from tests.support.planner_world import connected

    _allowance(monkeypatch, 25)
    connected(monkeypatch, "kimi")
    srv = kimi_standin.start()
    try:
        monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
        monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
        (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
        cfg = config.model_copy(update={"runs_root": tmp_path / "runs"})
        srv.replies = [{"tool_call": ("finish", {"message": "ready", "ready": True,
                                                 "reply": "A one-line fix.", "ticket": TICKET,
                                                 "setup": SETUP})}]
        tickets = tmp_path / "tickets"
        s = spec_session.Session(session_id=spec_session.new_session_id(), objective="total",
                                 planner={"model": "kimi/kimi-k3", "route": "kimi",
                                          "allowance_usd": 0.5})
        spec_session.append(s, "human", "total() is off by one")
        spec_session.save(s, tickets)

        # Advances the session by one planner turn under the metered run.
        async def drive(tracer, ledger):
            return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                          tickets_root=tickets, tracer=tracer, ledger=ledger)

        done = asyncio.run(spec_mod.metered_run(session=s, run_id="run-planner-api", config=cfg,
                                                config_path=CONFIG, tickets_root=tickets,
                                                drive=drive))
        sent = [x for x in srv.seen if x["method"] == "POST"]
    finally:
        srv.shutdown()
    assert done.status == "ready" and sent
    takes = [r for r in _lines(tickets, s.session_id) if r["op"] == "take"]
    assert len(takes) == len(sent), "one count per forwarded request"
    assert planning_requests.usage(tickets, s.session_id)["used"] == len(sent)


# The planner's helper searches count in the conversation, each held to what is left; at the
# allowance the search session is opened but no turn is sent and nothing more is counted.
def test_the_planner_s_helper_searches_count_in_the_conversation(tmp_path, monkeypatch):
    from harness.research import helper_search as hs
    from harness.research import routes
    from tests.research_vision.test_search_routes import (
        ITEM,
        rts_of,
        session_factory,
    )

    _allowance(monkeypatch, 5)
    session, opened = session_factory(items=[ITEM])
    route = routes.route_for("chatgpt", rts_of(monkeypatch), with_refusal=False)
    search = hs.RuntimeSearch(route, model="openai/gpt-6-luna", counter=hs.SearchCounter(limit=9),
                              session=session, status=lambda: route)
    s, tickets = _conversation(tmp_path)
    planning_requests.begin(s, tickets)
    search.search("haskap", 1)                          # its turn reports 2
    search.search("haskap", 1)
    assert planning_requests.usage(tickets, s.session_id)["used"] == 4
    assert opened[-1]["turn"]["max_requests"] == 3, "held to what the conversation has left"
    search.search("haskap", 1)
    assert opened[-1]["turn"]["max_requests"] == 1
    used = planning_requests.usage(tickets, s.session_id)["used"]
    with pytest.raises(request_limit.ScopePaused):
        search.search("haskap", 1)
    assert "turn" not in opened[-1], "opened, never sent"
    assert planning_requests.usage(tickets, s.session_id)["used"] == used


# ------------------------------------------------------------------ the allowance

# A turn given only the 2 requests left stops at them and ends paused; the next turn pauses before
# sending anything, with the pause recognised by `planning_requests.is_pause`.
def test_at_the_allowance_the_turn_pauses_before_sending(world, tmp_path, monkeypatch):
    _allowance(monkeypatch, 6)
    s, tickets = _conversation(tmp_path)
    world.requests = 4
    s = _turn(world, s, tickets, "run-spec-a1")
    _answer(s, tickets)
    # 2 left: the turn is given 2, its runtime stops at them, and the turn
    # ends paused at the conversation's allowance.
    with pytest.raises(request_limit.ScopePaused):
        _turn(world, s, tickets, "run-spec-a2")
    assert world.turns[-1]["max_requests"] == 2
    assert planning_requests.usage(tickets, s.session_id)["left"] == 0
    n = len(world.turns)
    with pytest.raises(request_limit.ScopePaused) as stop:
        _turn(world, spec_session.load(tickets, s.session_id), tickets, "run-spec-a3")
    assert len(world.turns) == n, "nothing was sent"
    assert planning_requests.is_pause(stop.value)
    assert planning_requests.usage(tickets, s.session_id)["used"] == 6


# `cli.cmd_spec_turn` exits 4 at the allowance with the MARKER line last on stderr, which
# `server.classify_turn_failure` turns into a planning_requests failure offering 10 in all.
def test_the_spec_turn_says_the_pause_on_its_last_line_and_the_page_offers_more(
        world, tmp_path, monkeypatch, capsys):
    import argparse

    from harness import cli
    from harness.ui import server

    _allowance(monkeypatch, 5)
    world.requests = 5
    s, tickets = _conversation(tmp_path)
    ns = argparse.Namespace(session_id=s.session_id, max_turns=4, tickets_root=str(tickets),
                            config=str(CONFIG), _config=world.config)
    assert cli.cmd_spec_turn(ns) == 0
    _answer(spec_session.load(tickets, s.session_id), tickets)
    assert cli.cmd_spec_turn(ns) == 4
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert last.startswith(planning_requests.MARKER)
    f = server.classify_turn_failure(4, last, s, 0.5)
    assert f["failure"] == "planning_requests"
    assert "5 of 5 model requests" in f["error"] and "Approve the larger budget" in f["recovery"]
    assert "10 in all" in f["recovery"]


# Builds a UIState that takes spec turns in this process and has no planner blocker.
# Returns: The state.
def _state(tmp_path, world, monkeypatch):
    from harness.ui import server
    from tests.support.ui_helpers import spec_turns_in_process

    st = server.UIState(config=world.config, config_path=CONFIG, tickets_root=tmp_path / "tickets")
    spec_turns_in_process(st)
    monkeypatch.setattr(st, "planner_blocker", lambda session: None)
    return st


# Polls the session's view until no turn is in flight, for up to 60 seconds.
# Returns: The view.
# Errors: AssertionError when the turn does not end in time.
def _wait(st, sid: str) -> dict:
    import time

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        view = st.session_view(spec_session.load(st.tickets_root, sid))
        if not view["in_flight"]:
            return view
        time.sleep(0.05)
    raise AssertionError("the turn did not end")


# On the page, a retry at the allowance starts no turn and shows the pause; "Keep it stopped"
# sends nothing; approving doubles the limit once (a resend is a duplicate) and retries the message.
def test_the_page_pauses_without_starting_a_turn_and_approving_doubles_and_retries(
        world, tmp_path, monkeypatch):
    _allowance(monkeypatch, 5)
    world.requests = 5
    s, tickets = _conversation(tmp_path)
    st = _state(tmp_path, world, monkeypatch)
    s = _turn(world, s, tickets, "run-spec-p1")
    _answer(s, tickets)
    spawned = []
    real_run = st.run_spec_turn
    st.run_spec_turn = lambda sid, **kw: (spawned.append(sid), real_run(sid, **kw))[1]
    code, view = st.retry_turn(s.session_id, "req-retry-0001")
    assert code == 202
    view = _wait(st, s.session_id)
    assert spawned == [], "no turn was started: the allowance is used"
    assert view["turn"]["failure"] == "planning_requests"
    assert view["planning_requests"]["used"] == 5 and view["planning_requests"]["limit"] == 5
    # "Keep it stopped": nothing is sent, the conversation says so.
    n = len(world.turns)
    code, kept = st.planning_budget(s.session_id, {"keep": True, "request_id": "req-keep-0001"})
    assert code == 200 and kept["turn"]["kept_stopped"] is True and len(world.turns) == n
    # Approve the larger budget: twice the limit, recorded as the person's,
    # and the saved message is retried (once, however often it is resent).
    code, _ = st.planning_budget(s.session_id, {"approve": True, "request_id": "req-more-0001"})
    assert code == 202
    view = _wait(st, s.session_id)
    code, again = st.planning_budget(s.session_id, {"approve": True, "request_id": "req-more-0001"})
    assert code == 200 and again.get("duplicate")
    assert spawned == [s.session_id]
    pr = view["planning_requests"]
    assert (pr["limit"], pr["used"], pr["approved_larger"]) == (10, 10, True)
    approvals = [r for r in _lines(tickets, s.session_id)
                 if r["op"] == "limit" and r.get("approved_larger")]
    assert len(approvals) == 1 and approvals[0]["by"] == planning_requests.APPROVED_BY
    assert view["turn"]["state"] == "completed" and view["turns"][-1]["who"] == "spec"


# ------------------------------------------------------------------ durable, concurrent, crash-safe

_CHILD = textwrap.dedent("""
    import os, signal, sys
    from types import SimpleNamespace
    from harness.subscription import planning_requests, request_limit
    tickets, sid, mode = sys.argv[1], sys.argv[2], sys.argv[3]
    planning_requests.begin(SimpleNamespace(session_id=sid), tickets)
    if mode == "read":
        print(planning_requests.usage(tickets, sid)["used"]); sys.exit(0)
    g, _ = request_limit.reserve(7)
    os.kill(os.getpid(), signal.SIGKILL)
""")


# Runs the _CHILD program in a fresh Python process for the conversation: mode "read" prints the
# used count; any other mode reserves 7 requests and kills itself with SIGKILL.
# Returns: The completed process.
def _child(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", _CHILD, *argv], cwd=ROOT, check=False,
                          capture_output=True, text=True, timeout=120)


# A turn killed with its grant open counts the grant as used and unreported; another process and
# the UI read the same count, and the next turn is given only what is left.
def test_a_turn_killed_mid_flight_counts_its_grant_and_the_count_survives_a_restart(
        world, tmp_path, monkeypatch):
    _allowance(monkeypatch, 20)
    world.requests = 3
    s, tickets = _conversation(tmp_path)
    s = _turn(world, s, tickets, "run-spec-k1")
    assert _child(str(tickets), s.session_id, "kill").returncode == -signal.SIGKILL
    u = planning_requests.usage(tickets, s.session_id)
    assert (u["used"], u["open"], u["unreported"]) == (10, 7, 7), "the killed turn at its grant"
    # Another process (a restarted server, the next turn) reads the same.
    got = _child(str(tickets), s.session_id, "read")
    assert got.returncode == 0 and got.stdout.strip() == "10"
    from harness.ui import server

    st = server.UIState(config=world.config, config_path=CONFIG, tickets_root=tickets)
    assert st.session_view(spec_session.load(tickets, s.session_id))["planning_requests"][
        "used"] == 10
    # The next turn is given only what is left.
    _answer(s, tickets)
    world.requests = 1
    _turn(world, s, tickets, "run-spec-k2")
    assert world.turns[-1]["max_requests"] == 10
    assert planning_requests.usage(tickets, s.session_id)["used"] == 11


_RACER = textwrap.dedent("""
    import sys
    from types import SimpleNamespace
    from harness.subscription import planning_requests, request_limit
    kind, where, sid = sys.argv[1], sys.argv[2], sys.argv[3]
    if kind == "planner":
        planning_requests.begin(SimpleNamespace(session_id=sid), where)
    else:
        request_limit.attach(where)
    got = 0
    while True:
        try:
            g, _ = request_limit.reserve(3)
        except request_limit.ScopePaused:
            break
        request_limit.settle(g, int(g))
        got += int(g)
        if request_limit.take_one() == "":
            got += 1
    print(got)
""")


# Four planner processes of one conversation, two of a run started from it, and a thread in this
# process, all at once: the conversation's count lands exactly on its allowance and the run's on its
# limit, neither in the other.
def test_planner_turns_racing_each_other_and_a_run_stay_within_each_limit(tmp_path, monkeypatch):
    _allowance(monkeypatch, 61)
    s, tickets = _conversation(tmp_path)
    planning_requests.begin(s, tickets)
    request_limit.reset()
    run_dir = tmp_path / "runs" / "run-race"
    request_limit.configure(limit=43, run_dir=run_dir)
    request_limit.reset()
    procs = [subprocess.Popen([sys.executable, "-c", _RACER, "planner", str(tickets),
                               s.session_id], cwd=ROOT, stdout=subprocess.PIPE, text=True)
             for _ in range(4)]
    procs += [subprocess.Popen([sys.executable, "-c", _RACER, "run", str(run_dir), "-"],
                               cwd=ROOT, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    mine: list[int] = []

    # Reserves and settles 2 requests at a time on the conversation's ledger until paused.
    def thread():
        # This process's planner thread too, on the same ledger.
        n = 0
        while True:
            try:
                g, _ = request_limit.reserve(2)
            except request_limit.ScopePaused:
                break
            request_limit.settle(g, int(g))
            n += int(g)
        mine.append(n)

    planning_requests.begin(s, tickets)
    t = threading.Thread(target=thread)
    t.start()
    t.join()
    got = [int(p.communicate(timeout=120)[0].strip()) for p in procs]
    assert sum(got[:4]) + sum(mine) == 61, (got, mine)
    assert sum(got[4:]) == 43
    assert planning_requests.usage(tickets, s.session_id)["used"] == 61
    assert request_ledger.consumed(run_dir)["requests"] == 43


# ------------------------------------------------------------------ the run started from it

# Creates a ready conversation with a ticket file whose planning used `used` requests
# (allowance 50).
# Returns: (the session, the tickets folder, the ticket path).
def _ticketed(tmp_path, monkeypatch, used: int):
    _allowance(monkeypatch, 50)
    s, tickets = _conversation(tmp_path)
    ticket = tickets / "T-1.md"
    ticket.write_text("# T-1\n")
    s.status, s.ticket_path = "ready", str(ticket)
    spec_session.save(s, tickets)
    planning_requests.begin(s, tickets)
    g, _ = request_limit.reserve(used)
    request_limit.settle(g, used)
    request_limit.reset()
    return s, tickets, ticket


# A run records its conversation's planning once, apart from its own count and limit; a resume's
# lineage adds runs but not planning, and the run's page shows planning and run counts apart.
def test_a_run_records_the_planning_it_came_from_and_counts_only_its_own(tmp_path, monkeypatch):
    from harness.record import events
    from harness.record.audit import AuditLog
    from harness.ui import reader

    s, tickets, ticket = _ticketed(tmp_path, monkeypatch, 9)
    runs = tmp_path / "runs"
    first = runs / "run-first"
    request_limit.configure(limit=30, run_dir=first)
    rec = planning_requests.associate(first, tickets, ticket)
    assert rec["session_id"] == s.session_id and rec["requests"] == 9 and rec["limit"] == 50
    assert rec["ledger"] == f"sessions/requests/{s.session_id}/request_ledger.jsonl"
    # Written once, however often the run starts its setup again.
    assert planning_requests.associate(first, tickets, ticket) == rec
    assert sum(1 for x in (first / request_ledger.FILE).read_text().splitlines()
               if json.loads(x)["op"] == "planning") == 1
    g, _ = request_limit.reserve(5)
    request_limit.settle(g, 5)
    assert request_limit.used() == 5 and request_limit.left() == 25, (
        "planning is not in the run's count or limit")
    assert request_ledger.consumed(first)["requests"] == 5
    # A resume of it: the lineage adds runs, never the planning.
    AuditLog(runs, "run-first").record(events.RunStart(
        objective="T", ticket_path=str(ticket), config=str(CONFIG), resumed_from="",
        tool_confinement=events.MIN_CONFINEMENT, role_instructions=events.ROLE_INSTRUCTIONS))
    AuditLog(runs, "run-second").record(events.RunStart(
        objective="T", ticket_path=str(ticket), config=str(CONFIG), resumed_from="run-first",
        tool_confinement=events.MIN_CONFINEMENT, role_instructions=events.ROLE_INSTRUCTIONS))
    request_limit.configure(limit=10, run_dir=runs / "run-second")
    g, _ = request_limit.reserve(2)
    request_limit.settle(g, 2)
    assert request_ledger.lineage_used(runs / "run-second")["requests"] == 7
    # The run's page: planning N + run M, each as counted.
    view = reader._request_usage(first)
    assert (view["planning"]["requests"], view["run"], view["limit"]) == (9, 5, 30)
    assert planning_requests.of_run(runs / "run-second")["requests"] == 9


# The setup of `harness run --ticket` writes the run's own limit first, then one planning line from
# the conversation that wrote the ticket; a resume does not record it again.
def test_the_cli_records_the_planning_after_the_run_s_limit(tmp_path, monkeypatch):
    import argparse

    from harness import cli
    from harness.record.audit import AuditLog

    _, tickets, ticket = _ticketed(tmp_path, monkeypatch, 4)
    w = World(tmp_path, monkeypatch)
    audit = AuditLog(w.runs, "run-cli")
    args = argparse.Namespace(config=str(CONFIG), request_limit=0, approved_plan="",
                              approve_larger=False, approved_by="", ticket=str(ticket),
                              tickets_root=str(tickets))
    assert cli._request_limit_setup(args, w.config, audit, None, "") == ""
    cli._record_planning(args, audit, "run-cli", "", w.config)
    ops = [json.loads(x)["op"] for x in (audit.dir / request_ledger.FILE).read_text().splitlines()]
    assert ops == ["limit", "planning"]
    assert planning_requests.of_run(audit.dir)["requests"] == 4
    resumed = AuditLog(w.runs, "run-cli-resume")
    cli._record_planning(args, resumed, "run-cli-resume", "run-cli", w.config)
    assert not (resumed.dir / request_ledger.FILE).exists(), "a resume does not record it again"


from tests.execution.test_run_frame import (
    frame,  # noqa: F401 - the run's frame, as a fixture
)


# `cmd_run --ticket` driven through the run frame (tests/execution/test_run_frame.py): the run's
# ledger has its own limit, then the planning line of the conversation that wrote the ticket, and
# the run's count is its own.
def test_harness_run_from_the_conversation_s_ticket_records_its_planning(
        frame, tmp_path, monkeypatch):  # noqa: F811
    from harness.decide import ticket_doc
    from tests.execution.test_run_frame import _ticket

    tickets = tmp_path / "t"
    _allowance(monkeypatch, 50)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix total")
    ticket = tickets / "0001-T-1.md"
    ticket.parent.mkdir(parents=True, exist_ok=True)
    ticket.write_text("x")
    s.status, s.ticket_path = "ready", str(ticket)
    spec_session.save(s, tickets)
    planning_requests.begin(s, tickets)
    g, _ = request_limit.reserve(6)
    request_limit.settle(g, 6)
    request_limit.reset()
    monkeypatch.setattr(ticket_doc, "parse", lambda _t: (_ticket(1), ""))
    frame.args.ticket = str(ticket)
    frame.cli.cmd_run(frame.args)
    run_dir = tmp_path / "runs" / "run-f"
    ops = [json.loads(x)["op"] for x in (run_dir / request_ledger.FILE).read_text().splitlines()]
    assert ops[0] == "limit" and ops.count("planning") == 1
    rec = planning_requests.of_run(run_dir)
    assert rec["session_id"] == s.session_id and rec["requests"] == 6
    assert request_ledger.consumed(run_dir)["requests"] == 0, "planning is not the run's"


# ------------------------------------------------------------------ the sandbox's view

# A spec turn's sandbox view binds its own conversation's ledger writable and a run's binds it
# read-only, never another conversation's; one visible from inside is reported as a problem.
def test_the_turn_s_view_holds_its_own_ledger_writable_and_a_run_s_read_only(tmp_path):
    from harness.runtime import record_scope

    tickets = tmp_path / "tickets"
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="o")
    spec_session.save(s, tickets)
    other = spec_session.Session(session_id=spec_session.new_session_id(), objective="o")
    spec_session.save(other, tickets)
    (planning_requests.folder(tickets, other.session_id)).mkdir(parents=True)

    # Stand-in for the sandbox binds: records the (source, mount point, writable) views that
    # `record_scope.View.mount` adds.
    class Binds:
        # Starts with no binds.
        def __init__(self):
            self.views = []

        # Ignores read-only path binds (the real one adds them to the sandbox's read_only list).
        def add_ro(self, p):
            pass

    # Returns: {mount point: writable} for the request-ledger binds of the scope's view.
    def mounted(scope):
        b = Binds()
        record_scope.View(scope).mount(b)
        return {str(dst): rw for src, dst, rw in b.views if "/requests/" in str(dst)}

    want = str(tickets / "sessions" / "requests" / s.session_id)
    turn = record_scope.Scope(tickets_root=str(tickets), command="spec-turn",
                              sessions=[s.session_id], writable_sessions=[s.session_id])
    assert mounted(turn) == {want: True}
    run = record_scope.Scope(tickets_root=str(tickets), command="run", sessions=[s.session_id])
    assert mounted(run) == {want: False}, "the run reads it; another conversation's is not there"
    # Seen from inside, another conversation's ledger is a problem.
    (planning_requests.folder(tickets, other.session_id) / request_ledger.FILE).write_text("{}\n")
    probs = record_scope.visible_problems(record_scope.Scope(
        tickets_root=str(tickets), sessions=[s.session_id]))
    assert any(other.session_id in p and "request ledger" in p for p in probs)


# ------------------------------------------------------------------ Check again

# The person's Check again runs its helper search on a durable request ledger in the state folder,
# settled (none open) with the requests the turn reported, or the helper's bound.
def test_check_again_s_helper_turn_is_on_a_durable_request_ledger(tmp_path, monkeypatch):
    from harness import paths
    from harness.research import helper_search as hs
    from harness.research import refusals, routes
    from tests.research_vision.test_search_routes import (
        ITEM,
        rts_of,
        session_factory,
    )

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    rts = rts_of(monkeypatch)
    session, _ = session_factory(items=[ITEM])
    real = hs.RuntimeSearch

    monkeypatch.setattr(hs, "RuntimeSearch", lambda route, **kw: real(
        route, **{**kw, "session": session}))
    refusals.record("chatgpt", "search is not available for this account", source="run")
    out = refusals.check_again("chatgpt", rts=rts)
    assert out["outcome"] in ("searched", "refused", "failed"), out
    got = request_ledger.consumed(tmp_path / "state" / refusals.CHECKS_LEDGER)
    assert got["source"] == "ledger" and got["open"] == 0
    assert got["requests"] == (out.get("usage") or {}).get("requests", routes.HELPER_MAX_REQUESTS)
    assert got["requests"] > 0


# ------------------------------------------------------------------ the sandboxed turn, end to end

# Provides `plan_ui_for(route)`, which starts the real UI on that plan's stand-ins; stops each UI
# started, after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Marks a test slow and toolchain, skipped without a sandbox or Landlock ABI 6.
# Returns: The marked test.
def _live(test):
    from harness.runtime import confine, sandbox

    can, why = sandbox.available()
    for mark in (pytest.mark.slow, pytest.mark.toolchain,
                 pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
                 pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        test = mark(test)
    return test


# Returns: The skip mark for when the pinned Codex runtime is not installed.
def _codex():
    from tests.support.plan_standin import needs_codex

    return needs_codex()


# The real UI, each turn a sandboxed `harness spec-turn` on the plan's runtime: the conversation's
# ledger in the tickets folder (outside the sandbox) holds exactly the requests each turn's record
# says it made, under the person's saved allowance of 37, and the page shows them.
@_live
@pytest.mark.parametrize("route", [pytest.param("chatgpt", marks=_codex()), "kimi-code"])
def test_a_sandboxed_conversation_counts_every_turn_in_its_own_ledger(plan_ui_for, route):
    from harness.runtime import request_settings
    from tests.support.planner_world import (
        ANSWER,
        api,
        audit_of,
        open_conversation,
        send,
        settle,
    )

    ui, _plan = plan_ui_for(route)
    # The person's setting, saved where the sandboxed turn cannot read it:
    # handed in by its supervisor.
    assert request_settings.save({"planning": 37})["ok"]
    sid = open_conversation(ui)
    asked = settle(ui, sid)
    assert asked["turn"]["state"] == "completed", asked["turn"]
    done = send(ui, sid, ANSWER)
    assert done["status"] == "ready"
    made = sum(int(e.get("requests") or 0) for run_id in done["run_ids"]
               for e in audit_of(ui, run_id) if e["event"] == "plan_call")
    tickets = ui["state"].tickets_root
    u = planning_requests.usage(tickets, sid)
    assert made > 0 and u["used"] == made and u["open"] == 0, (u, made)
    assert u["limit"] == 37 and _lines(tickets, sid)[0]["limit"] == 37
    assert {r["op"] for r in _lines(tickets, sid)} >= {"limit", "reserve", "settle"}
    _, view = api(ui, "GET", f"/api/session/{sid}")
    assert view["planning_requests"]["used"] == made
