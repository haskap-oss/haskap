# tests/loops/test_loop_request_count.py
# Purpose: Checks that a loop's request count is the run's request ledger's count.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Every request a loop operation makes is tagged with that operation in the run's
# ledger (harness.subscription.request_ledger), the loop reads its count there, and
# a call reserves its real bound (harness.loop.calls.request_bound: the plan call's
# bound and its nudge). Invariants, over seeded random loops:
# * the loop's recorded count equals the ledger's count of its lines, which is
#   never below what was actually sent (reported, unreported or stopped turns and
#   unsettled grants alike);
# * no operation starts unless the count plus its bound fits the loop's limit; a
#   loop that ends on its request bound ends only when the next one would not fit;
# * a resumed loop counts the runs it continues: its count is the sum of the
#   lineage's ledgers.
# Simulated: stand-in agents (tests/support/loop_world.py) send through the real
# request_limit paths; no model is called.

from __future__ import annotations

import asyncio
import random

import pytest

from harness.loop import state
from harness.subscription import plan_role, request_ledger, request_limit
from tests.support import loop_world as lw

LOOP = """
start: propose
states:
  propose: {action: build, agent: builders, iteration: true, next: [{if: bounds_left, to: propose}, {else: done}]}
  done: {action: end, outcome: target_unmet}
success: [target_met]
"""
ROLES = [{"key": "builders", "profile": "builder", "role": "builder", "builders": 2}]


# Random request traffic for stand-in builds, drawn from what real paths do: proxy
# takes (some refused and given back), plan turns settled as reported, stopped
# (counted one more), unreported (counted at their whole grant) or never settled.
# State: `sent` is a lower bound of the requests really sent; `starts` holds the
# loop's count when each build started.
class _World:
    # Stores the random source and the per-call bound and starts the counters at zero.
    def __init__(self, rng: random.Random, bound: int):
        self.rng, self.bound = rng, bound
        self.sent = 0                   # what was really sent, at least
        self.starts: list[int] = []     # the loop's count when each build started
        self.n = 0

    # Reserves a random number of requests, counts a random share as sent, and settles
    # the grant as `kind` says ("killed" leaves it unsettled).
    def _turn(self, kind: str) -> None:
        want = self.rng.randint(1, self.bound)
        g, _ = request_limit.reserve(want)
        truly = self.rng.randint(0, int(g))
        self.sent += truly
        if kind == "reported":
            request_limit.settle(g, truly)
        elif kind == "stopped":
            out = {"status": "interrupted", "requests": max(0, truly - 1)}
            request_limit.settle(g, plan_role.turn_requests(out, [], g),
                                 reported=plan_role.reported_requests(out, []))
        elif kind == "unreported":
            request_limit.settle(g, None)
        # "killed": reserved, sent, never settled.

    # Stand-in build step: records the loop's current count, spends a random request
    # budget in takes and turns, then writes a new version of a.txt.
    # Errors: raises request_limit's limited stop when a take hits the run's limit.
    def edit(self, wt, req):
        self.starts.append(sum(request_limit.usage(loop=0).values()))
        budget = self.rng.randint(0, self.bound)
        while budget > 0:
            kind = self.rng.choice(["take", "take", "reported", "stopped", "unreported", "killed"])
            if kind == "take":
                rid = request_ledger.new_id()
                if request_limit.take_one(rid):
                    raise request_limit.limited_stop(0)  # the run's limit: it pauses
                if self.rng.random() < 0.2:
                    request_limit.untake(rid)            # refused before it was sent
                else:
                    self.sent += 1
                budget -= 1
            else:
                self._turn(kind)
                budget -= self.bound                     # a turn may use the whole bound
        self.n += 1
        (wt / "a.txt").write_text(f"v{self.n}")


# Runs the request-bounded LOOP with a random step count and limit for `seed`.
# Returns: (outcome, audit log, world, per-call bound, request limit, agents).
def _run(tmp, seed: int, *, run_id="run-q1", resumed_from="", limit=None, world=None, repo=None,
         agents=None):
    rng = random.Random(seed)
    steps = rng.randint(1, 9)
    bound = steps + 1                                    # the plan bound and its nudge
    world = world or _World(rng, bound)
    world.bound = bound
    repo = repo or lw.make_repo(tmp, {"a.txt": "x"})
    agents = agents or lw.Standin(repo, builds={"propose": [{0: world.edit, 1: world.edit}]},
                                  requests_each=0)
    limit = limit or rng.randint(bound, 8 * bound)
    ph = lw.phase(LOOP, roles=ROLES, bounds={"requests": limit, "iterations": 50})
    out, log = asyncio.run(lw.run_loop(tmp=tmp, repo=repo, agents=agents, phase_=ph,
                                       ticket_=lw.ticket(files=("a.txt",)), steps=steps,
                                       run_id=run_id, resumed_from=resumed_from))
    return out, log, world, bound, limit, agents


# Checks, over 12 seeds, that the loop's used requests equal the ledger's count,
# are at least what was sent, that every build started with its whole bound left,
# and that a request-bound ending states the true reason.
@pytest.mark.parametrize("seed", range(12))
def test_the_loops_count_is_the_ledgers_and_no_build_starts_past_its_bound(tmp_path, seed):
    out, log, world, bound, limit, _ = _run(tmp_path, seed)
    doc = state.latest(log.dir)
    book = request_ledger.read(log.dir)
    by_op = book.usage(loop=0)
    used = doc["bounds"]["used"]["requests"]
    # One count: the loop's is the ledger's, every line of it the loop's.
    assert used == sum(by_op.values()) == request_ledger.consumed(log.dir)["requests"]
    # Never below what was sent: unsettled grants and unreported turns at
    # their grant, a stopped turn one more.
    assert used >= world.sent
    c = request_ledger.consumed(log.dir)
    assert c["confirmed"] <= c["requests"]
    assert c["requests"] - c["confirmed"] == c["unreported"] + c["stopped"]
    # Each build started only where its whole bound fitted.
    assert world.starts and all(n + bound <= limit for n in world.starts), (world.starts, limit)
    # A loop that ends on its requests says truthfully why: the limit was
    # reached, or the next call's whole bound would not fit in what is left.
    end = lw.lines(log, "loop_outcome")[-1]
    if out.status == "escalated_request_bound":
        assert end["kind"] == "resources_exhausted" and used + bound > limit, (used, bound, limit)
        if used >= limit:
            assert end["detail"].endswith(f": the request bound ({used} of {limit}) was reached"), end
        else:
            left = limit - used
            assert end["detail"].endswith(
                f": the next call could need up to {bound} model request{'s' * (bound != 1)} and "
                f"only {left} of the loop's {limit} {'is' if left == 1 else 'are'} left"), end


# Checks that a loop paused at the run's request limit saves the ledger's count,
# and that its resume counts both runs' ledgers and starts builds only where the
# bound fits.
@pytest.mark.parametrize("seed", range(4))
def test_a_resumed_loop_counts_the_runs_it_continues(tmp_path, seed, monkeypatch):
    real = request_limit.configure

    # Wraps request_limit.configure to set a run limit of 6 + seed when none is given.
    def limited(*, limit, **kw):
        return real(limit=limit if limit is not None else 6 + seed, **kw)

    monkeypatch.setattr(request_limit, "configure", limited)
    world = _World(random.Random(seed), 0)
    repo = lw.make_repo(tmp_path, {"a.txt": "x"})
    agents = lw.Standin(repo, builds={"propose": [{0: world.edit, 1: world.edit}]},
                        requests_each=0)
    with pytest.raises(request_limit.ScopePaused):
        _run(tmp_path, seed, limit=400, world=world, repo=repo, agents=agents)
    run1 = tmp_path / "runs" / "run-q1"
    first = request_ledger.read(run1).usage(loop=0)
    # Paused mid-operation: the state it saved holds what the ledger counted
    # (the operation's reservation released, its requests in).
    assert state.latest(run1)["bounds"]["used"]["requests"] == sum(first.values()) > 0
    monkeypatch.setattr(request_limit, "configure", real)
    world.starts.clear()
    _out2, log2, _w, bound, _l, _r = _run(tmp_path, seed, run_id="run-q2", resumed_from="run-q1",
                                         limit=400, world=world, repo=repo, agents=agents)
    assert world.starts, "the resumed loop built again"
    doc = state.latest(log2.dir)
    own = request_ledger.read(log2.dir).usage(loop=0)
    assert doc["bounds"]["used"]["requests"] == sum(first.values()) + sum(own.values())
    assert all(sum(first.values()) + n + bound <= 400 for n in world.starts)
