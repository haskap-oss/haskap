# tests/subscriptions/test_request_limit_sharing.py
# Purpose: Checks that plan calls running at once under a run's request limit share what
#   is left (harness.subscription.request_limit.reserve), and that the limit still holds
#   exactly.
# Used by: pytest (scripts/run_tests.py collects it).
# Each turn is given at most an equal share of what is free between the calls admitted
# to run at once that hold no reservation, so one call cannot reserve everything and
# pause the others. A call stopped at its share continues in its own session while the
# run has requests left, and the pause's record keeps what is used and what is reserved
# apart, while its words carry no count (calls running then settle more after it).
# Real: plan_role.run_role_on_plan (its gate, request_limit.admit, the per-turn
# reservation and settlement, the run's ledger on disk). Stand-in: the plan runtime's
# session. Each call needs a number of requests; a turn sends what it needs up to its
# grant, and a turn that needs more sends its grant plus the route's margin (the most a
# best-effort runtime sends before its stop lands) and stops at its bound.

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from pathlib import Path

import pytest

from harness.subscription import classify, plan_role, request_enforcement, request_limit

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
MODEL = "openai/gpt-5.6-terra"
LIMIT, USED_BEFORE = 40, 13


# Test world for concurrent plan calls: per session name (in the order sessions open),
# what the call needs, the requests sent for it and each turn's grant. Configures the
# run's limit with USED_BEFORE already used and replaces plan_role.session with Session.
class World:
    # Sets the environment, barriers and patches, and configures the request limit in a
    # scratch run folder.
    def __init__(self, tmp: Path, monkeypatch, *, needs: dict[str, int], margin: int):
        self.needs, self.margin = dict(needs), margin
        self.sent: dict[str, int] = dict.fromkeys(needs, 0)
        self.grants: dict[str, list[int]] = {n: [] for n in needs}
        self.lock = threading.Lock()
        # Every call's session is open before any reserves (the calls start
        # together), and every first turn is under way before any ends.
        self.opened = threading.Barrier(len(needs), timeout=10)
        self.started = threading.Barrier(len(needs), timeout=3)
        self.wait_for: dict[str, threading.Event] = {}
        self.done: dict[str, threading.Event] = {n: threading.Event() for n in needs}
        # Set by a test: no plan session opens before it is set.
        self.opens_after: threading.Event | None = None
        monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", str(LIMIT))
        monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
        monkeypatch.setenv("HASKAP_PLAN_MAX_CONCURRENT", str(len(needs)))
        monkeypatch.setattr(plan_role, "_gates", {})
        monkeypatch.setattr(request_enforcement, "overshoot",
                            lambda provider, fresh=False: margin)
        monkeypatch.setattr(plan_role, "session", self._session)
        self.config = _config(tmp)
        run_dir = tmp / "run"
        run_dir.mkdir()
        self.run_dir = run_dir
        request_limit.configure(limit=LIMIT, run_dir=run_dir)
        request_limit.settle(None, USED_BEFORE)

    # Stand-in for plan_role.session: names the next unopened call, waits until every
    # call's session is open, and returns a Session and its thread info.
    def _session(self, **_k):
        with self.lock:
            name = next(n for n in self.needs if n not in getattr(self, "_named", set()))
            self._named = getattr(self, "_named", set()) | {name}
        if self.opens_after is not None:
            assert self.opens_after.wait(10)
        try:
            self.opened.wait()
        except threading.BrokenBarrierError:
            pass
        return Session(self, name), {"thread_id": f"T-{name}", "resumed": False}

    # Runs one synthesizer call on the plan path.
    # Returns: The call's result.
    async def run(self, name: str):
        from harness.agents import schemas
        from harness.config import ModelSpec
        from harness.models import Role

        result, _ = await plan_role.run_role_on_plan(
            role=Role.SYNTHESIZER, spec=ModelSpec(model=MODEL), message=f"call {name}",
            response_schema=schemas.SynthesisOut, config=self.config, config_path=CONFIG,
            workspace=None)
        return result

    # Runs every call at once.
    # Returns: A dict of call name to result or raised exception.
    def all(self) -> list:
        # Gathers all calls, returning exceptions instead of raising them.
        async def go():
            return await asyncio.gather(*(self.run(n) for n in self.needs),
                                        return_exceptions=True)
        return dict(zip(self.needs, asyncio.run(go()), strict=True))


# Stand-in plan runtime session for one call of World: each turn sends what the call
# still needs up to its grant, or its grant plus the margin and stops at the bound.
class Session:
    # Binds the session to its world and call name.
    def __init__(self, world: World, name: str):
        self.world, self.name = world, name
        self.on_item = self.on_started = self.server = None
        self.turns = 0

    # Runs one turn: records the grant, waits at the start barrier (and any wait_for
    # event) on the first turn, then completes or stops at the bound.
    # Returns: A turn result dict with status, text, requests and failure.
    def turn(self, *, text, images, output_schema, effort=None, timeout=5400, cancelled=None,
             max_requests=None, idle_seconds=None):
        from tests.support.claude_standin import minimal

        w, first = self.world, self.turns == 0
        self.turns += 1
        w.grants[self.name].append(int(max_requests))
        if first:
            with contextlib.suppress(threading.BrokenBarrierError):
                w.started.wait()
            if self.name in w.wait_for:
                assert w.wait_for[self.name].wait(10)
        need = w.needs[self.name] - w.sent[self.name]
        if need <= max_requests:
            w.sent[self.name] += need
            return {"status": "completed", "text": json.dumps(minimal(output_schema)),
                    "usage": {}, "requests": need, "failure": None, "runtime": {}}
        # It goes on past its grant until the stop lands: the route's margin.
        n = int(max_requests) + w.margin
        w.sent[self.name] += n
        return {"status": "failed", "text": "", "usage": {}, "requests": n,
                "failure": classify.Failure(classify.BOUND,
                                            f"stopped at the request bound of {max_requests}",
                                            code="haskapRequestBound").view(),
                "runtime": {}}

    # Marks the call as ended.
    def close(self):
        # The call has ended: its turns are settled and it left its place.
        self.world.done[self.name].set()


# Returns the pipeline config with scratch runs and repository folders.
def _config(tmp: Path):
    from harness.config import load_config

    return load_config(CONFIG).model_copy(update={"runs_root": tmp / "runs", "repo_path": tmp})


# Autouse fixture: resets the request limit before and after each test.
@pytest.fixture(autouse=True)
def _fresh_limit():
    request_limit.reset()
    yield
    request_limit.reset()


# Returns the reserve operations from the run's request ledger.
def _reserves(run_dir: Path) -> list[dict]:
    from harness.subscription import request_ledger

    return [json.loads(ln) for ln in (run_dir / request_ledger.FILE).read_text().splitlines()
            if json.loads(ln).get("op") == "reserve"]


# Checks that two calls of 11 requests with 27 left both finish, neither first
# reservation takes everything, and the total stays within the limit.
@pytest.mark.parametrize("margin", [2, 0], ids=["best-effort", "hard"])
def test_two_reviewers_starting_together_both_proceed_within_the_limit(tmp_path, monkeypatch,
                                                                       margin):
    w = World(tmp_path, monkeypatch, needs={"security": 11, "design": 11}, margin=margin)
    out = w.all()
    assert all(r is not None and not isinstance(r, BaseException) for r in out.values()), out
    assert w.sent == {"security": 11, "design": 11}
    assert request_limit.used() == USED_BEFORE + 22 <= LIMIT
    first = [r["n"] for r in _reserves(w.run_dir)[:2]]
    assert all(n < LIMIT - USED_BEFORE for n in first), first
    assert sum(first) <= LIMIT - USED_BEFORE


# Checks that three calls with 27 free and a margin of 2 each get a first grant of 7.
def test_three_calls_at_once_share_what_is_left_evenly(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, needs={"a": 7, "b": 7, "c": 7}, margin=2)
    out = w.all()
    assert all(r is not None and not isinstance(r, BaseException) for r in out.values()), out
    # 27 free, three calls each holding 2 for a late stop: 7 each.
    assert sorted(g[0] for g in w.grants.values()) == [7, 7, 7]
    assert request_limit.used() == USED_BEFORE + 21 <= LIMIT


# Checks that a call stopped at its share continues in its own session once another call
# gives requests back, and finishes within the limit.
def test_a_call_stopped_at_its_share_goes_on_when_requests_came_back(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, needs={"a": 20, "b": 3}, margin=0)
    w.wait_for["a"] = w.done["b"]
    out = w.all()
    assert all(r is not None and not isinstance(r, BaseException) for r in out.values()), out
    # Its share (13 or 14, by which of the two reserved first), then the rest.
    assert w.grants["a"][0] in (13, 14) and len(w.grants["a"]) == 2, w.grants
    assert w.sent == {"a": 20, "b": 3}
    assert request_limit.used() == USED_BEFORE + 23 <= LIMIT


# Checks that plan turns starting while an API call runs leave it its share: the API
# call's next request is counted, not refused, though each plan turn asks for the whole
# limit. Real: roles.run_role around a stand-in conversation whose requests are counted
# as the egress proxy counts them (request_limit.take_one); the plan calls as above.
def test_plan_turns_leave_an_api_call_running_beside_them_its_share(tmp_path, monkeypatch):
    from harness.agents import roles as roles_mod
    from harness.agents.schemas import SynthesisOut
    from harness.config import ModelSpec
    from harness.models import Role

    w = World(tmp_path, monkeypatch, needs={"a": 7, "b": 7}, margin=0)
    w.opens_after, api_done = threading.Event(), threading.Event()
    w.wait_for = {"a": api_done, "b": api_done}
    refused: list[str] = []

    # The API call's conversation: one request, then its next one once both plan turns
    # have reserved and are under way.
    class _Conversation:
        agent = state = None

        # Accepts what run_role gives it.
        def __init__(self, **_kw):
            pass

        # Ignores the message.
        def send_message(self, _m):
            pass

        # Sends one request, lets the plan calls start, sends the next one when both
        # plan turns hold their grants, and lets the plan turns end.
        async def arun(self):
            refused.append(request_limit.take_one())
            w.opens_after.set()
            for _ in range(500):
                if all(w.grants[n] for n in w.needs):
                    break
                await asyncio.sleep(0.01)
            refused.append(request_limit.take_one())
            api_done.set()

    real_agent = roles_mod.build_agent
    monkeypatch.setattr(roles_mod, "Conversation", _Conversation)
    monkeypatch.setattr(roles_mod, "build_agent", lambda **k: real_agent(**k)
                        if k["spec"].model == MODEL else object())
    monkeypatch.setattr(roles_mod, "_parse_finish", lambda *_a: None)
    monkeypatch.setattr(roles_mod, "stopped_by_the_sdk", lambda _c: True)

    # The API call and both plan calls at once.
    async def go():
        api = roles_mod.run_role(
            role=Role.SYNTHESIZER, spec=ModelSpec(model="anthropic/claude-opus-5"),
            message="m", response_schema=SynthesisOut, config=w.config,
            config_path=CONFIG)
        return await asyncio.gather(api, *(w.run(n) for n in w.needs), return_exceptions=True)

    out = asyncio.run(go())
    assert not [r for r in out if isinstance(r, BaseException)], out
    assert refused == ["", ""], refused
    assert all(w.grants[n] for n in w.needs) and w.sent == {"a": 7, "b": 7}
    assert request_limit.used() == USED_BEFORE + 2 + 14 <= LIMIT


# Checks that calls needing far more than is left pause at the limit, send no more than
# was left, and each get at least one turn.
@pytest.mark.parametrize("calls", [2, 3])
def test_calls_that_would_overshoot_are_stopped_at_the_limit_exactly(tmp_path, monkeypatch,
                                                                     calls):
    names = ["a", "b", "c"][:calls]
    w = World(tmp_path, monkeypatch, needs=dict.fromkeys(names, 30), margin=2)
    out = w.all()
    assert all(isinstance(r, request_limit.ScopePaused) for r in out.values()), out
    assert all(r.reason == "limit" for r in out.values())
    assert sum(w.sent.values()) <= LIMIT - USED_BEFORE
    assert request_limit.used() <= LIMIT
    # Every call was given a turn: none was starved by another's reservation.
    assert all(w.grants[n] for n in names), w.grants


# Checks that the RequestLimitPaused record gives used and reserved apart, that the pause
# message says part of the limit was reserved by calls running then with no count (it
# would be outdated once they settle), and says the limit is used once the reservation
# is settled.
def test_the_pause_record_keeps_used_and_reserved_apart_and_its_words_no_count(tmp_path):
    from harness.record import events

    # Stand-in audit log that keeps recorded events in a list.
    class Audit:
        # Starts with no rows.
        def __init__(self):
            self.rows = []

        # Keeps one event.
        def record(self, ev):
            self.rows.append(ev)

    audit = Audit()
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    request_limit.configure(limit=LIMIT, run_dir=run_dir, audit=audit)
    request_limit.settle(None, USED_BEFORE)
    g, _ = request_limit.reserve(LIMIT)
    assert int(g) == LIMIT - USED_BEFORE
    with pytest.raises(request_limit.ScopePaused) as stop:
        request_limit.reserve(5)
    said = stop.value.detail
    assert ("this run's request limit of 40 model requests had no room for another turn, "
            "with part of it reserved by calls running then") in said, said
    assert "used its request limit" not in said and "13" not in said and "27" not in said
    [rec] = [e for e in audit.rows if isinstance(e, events.RequestLimitPaused)]
    assert (rec.used, rec.reserved, rec.limit) == (13, 27, 40)
    # Once what was reserved is used, the words are the limit used.
    request_limit.settle(g, 27)
    with pytest.raises(request_limit.ScopePaused) as again:
        request_limit.reserve(5)
    assert "this run used its request limit of 40 model requests" in again.value.detail
    assert "40 of 40" not in again.value.detail
