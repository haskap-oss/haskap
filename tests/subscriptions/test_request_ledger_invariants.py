# tests/subscriptions/test_request_ledger_invariants.py
# Purpose: Checks the request ledger's accounting under any order of its operations,
#   with a seeded randomised model of what was really sent.
# Used by: pytest (scripts/run_tests.py collects it).
# Each case drives a lineage of runs (harness.subscription.request_ledger,
# request_limit) through random orders of: a turn reserved and settled as its runtime
# reported it, reported nothing (it raised), or stopped mid-request (one more, within
# its grant); a turn reserved and never settled (the process was killed); the egress
# proxy's takes, some refused and given back; a retry or a move to a backup connection;
# a second process of the run writing to the same ledger; a settle written again after a
# restart; and resumes, each a new run continuing the last. Runs with no ledger may be
# in the lineage: one an earlier build made, one that may have sent requests and kept no
# count (with or without a request limit on its record), and one that never sent
# anything.
# Invariants after every case: never an under-count; confirmed (as runtimes reported, or
# the proxy sent) never exceeds the count nor what was sent, and the rest is exactly the
# conservative part (unsettled grants, unreported turns, stopped turns' one more); a
# lineage's count is the sum of its runs'; a run with no ledger that may have sent
# requests is unknown, never 0, and one that sent nothing is 0; a resume's default limit
# counts an unknown run at the limit it recorded, and with none recorded nothing is
# left; and the run page's request usage (harness.ui.reader) shows the ledger's figures.
# Synthetic records; no model.

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from harness.record import run_build
from harness.subscription import plan_role, request_ledger, request_limit

AUTHORIZED = 400


# Autouse fixture: resets the request limit before and after each test.
@pytest.fixture(autouse=True)
def _fresh():
    request_limit.reset()
    yield
    request_limit.reset()


# Creates a run folder whose audit log starts with run_start (without the ledger feature
# when earlier) followed by rows.
# Returns: The run folder.
def _start(runs: Path, run_id: str, resumed_from: str = "", *, earlier: bool = False,
           rows: tuple = ()) -> Path:
    d = runs / run_id
    d.mkdir(parents=True)
    start = {"event": "run_start", "run_id": run_id, "resumed_from": resumed_from,
             **({} if earlier else {"features": list(run_build.FEATURES), "schema_version": 7,
                                    "role_instructions": "agent-context"})}
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (start, *rows)))
    return d


# Runs with no ledger: what each one's record holds.
UNLEDGERED = {
    "unrecorded": ({"event": "plan_call", "role": "builder", "requests": 7},),
    "unrecorded-limited": ({"event": "request_limit_set", "limit": 30},
                           {"event": "plan_call", "role": "builder", "requests": 7}),
    "unstarted": ({"event": "run_interrupted"},),
}


# Reference model of a lineage: per run, the requests really sent, the requests reported
# or proxied, and the kind of each run that has no ledger. Its operations drive the real
# ledger and update the model alongside.
class Model:
    # Starts with empty per-run counts.
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.sent: dict[str, int] = {}          # run id -> requests really sent
        self.said: dict[str, int] = {}          # run id -> requests reported or proxied
        self.unledgered: dict[str, str] = {}   # run id -> what kind of run with no ledger

    # Reserves one turn and ends it as kind says (reported, stopped, unreported, resent
    # or killed), recording what was really sent.
    # Errors: AssertionError when the reservation is not the ledger's last line.
    def turn(self, run: str, run_dir: Path, kind: str) -> None:
        want = self.rng.randint(1, 12)
        margin = self.rng.choice([0, 0, 2])
        g, _ = request_limit.reserve(want, margin)
        # Written down before it is sent.
        lines = (run_dir / request_ledger.FILE).read_text().splitlines()
        assert json.loads(lines[-1])["id"] == g.rid and json.loads(lines[-1])["op"] == "reserve"
        truly = self.rng.randint(0, int(g))
        self.sent[run] += truly
        if kind == "reported":
            request_limit.settle(g, truly)
            self.said[run] += truly
        elif kind == "stopped":
            # Stopped while a request was in flight: the runtime counted only
            # the answers it got.
            out = {"status": "interrupted", "requests": max(0, truly - 1)}
            request_limit.settle(g, plan_role.turn_requests(out, [], g),
                                 reported=plan_role.reported_requests(out, []))
            self.said[run] += max(0, truly - 1)
        elif kind == "unreported":
            request_limit.settle(g, None)
        elif kind == "resent":
            request_limit.settle(g, truly)
            self.said[run] += truly
            # A record written again after a restart: counted once.
            request_limit.settle(g, truly)
            with request_ledger.Book(run_dir).tx() as tx:
                tx.append({"op": "settle", "id": g.rid, "spent": truly + 5})
        # "killed": never settled.

    # Makes n proxy takes, from this process (some refused and given back twice) or
    # written by another process of the run.
    def takes(self, run: str, n: int, *, other_process: Path | None = None) -> None:
        for _ in range(n):
            rid = request_ledger.new_id()
            if other_process is not None:
                # Another process of the run (a helper, the proxy elsewhere).
                with request_ledger.Book(other_process).tx() as tx:
                    tx.append({"op": "take", "id": rid, "n": 1})
                refused = False
            else:
                assert request_limit.take_one(rid) == ""
                refused = self.rng.random() < 0.25
                if refused:
                    request_limit.untake(rid)        # refused before it was sent
                    request_limit.untake(rid)        # and said twice: once
            if not refused:
                self.sent[run] += 1
                self.said[run] += 1


# Asserts every invariant over the lineage's run folders: per-run counts, the lineage
# total, the unknown runs, what the page shows and the resume's default limit.
def _check(runs_dirs: list[Path], model: Model) -> None:
    from harness.ui import reader

    total = confirmed = 0
    for d in runs_dirs:
        c = request_ledger.consumed(d)
        if d.name not in model.sent:                      # no ledger
            kind = model.unledgered[d.name]
            if kind == "unstarted":
                assert (c["requests"], c["source"]) == (0, "none"), c
                continue
            assert c["requests"] is None and c["confirmed"] is None, c     # never 0
            assert c["source"] == ("unsupported" if kind == "earlier" else "unrecorded"), c
            assert c["limit"] == (30 if kind == "unrecorded-limited" else None), c
            assert reader._request_usage(d)["run"] is None
            continue
        sent, said = model.sent[d.name], model.said[d.name]
        assert c["requests"] >= sent, (d.name, c, sent)                       # never under
        assert said == c["confirmed"] <= sent <= c["requests"], (d.name, c, said, sent)
        assert c["requests"] - c["confirmed"] == c["unreported"] + c["stopped"], c
        shown = reader._request_usage(d)
        assert (shown["run"], shown["confirmed"]) == (c["requests"], c["confirmed"])
        assert sum(shown["conservative"].values()) == c["requests"] - c["confirmed"]
        total += c["requests"]
        confirmed += c["confirmed"]
    lin = request_ledger.lineage_used(runs_dirs[-1])
    assert (lin["requests"], lin["confirmed"]) == (total, confirmed)
    unknown = [d.name for d in reversed(runs_dirs) if model.unledgered.get(d.name, "unstarted")
               != "unstarted"]
    assert lin["unsupported"] == unknown, (lin, unknown)
    shown = reader._request_usage(runs_dirs[-1])["lineage"]
    if len(runs_dirs) > 1:
        assert (shown["requests"], shown["confirmed"], shown["runs"], shown["unknown"]) == (
            total, confirmed, len(runs_dirs), unknown)
    else:
        assert shown is None
    # A resume's default: unknown runs at their recorded limit; none recorded,
    # nothing left. Never as if they had sent nothing.
    from harness.subscription import request_budget

    got = request_budget.for_resume(None, runs_dirs[-1], None, None)
    limits = [30 if model.unledgered[r] == "unrecorded-limited" else None for r in unknown]
    if None in limits:
        assert got["limit"] == 0, got
    else:
        assert got["limit"] <= max(0, AUTHORIZED - total - sum(limits)), (got, total, limits)
    assert got["lineage_used"] >= total + sum(n or 0 for n in limits)


# Checks the invariants after a random lineage of runs and operations (40 seeds).
@pytest.mark.parametrize("seed", range(40))
def test_the_ledger_never_under_counts_and_every_figure_is_its_own(tmp_path, seed):
    rng = random.Random(seed)
    model = Model(rng)
    runs = tmp_path / "runs"
    dirs: list[Path] = []
    if rng.random() < 0.3:
        dirs.append(_start(runs, "run-old", earlier=True))
        model.unledgered["run-old"] = "earlier"
    for r in range(rng.randint(1, 4)):
        run = f"run-{r}"
        if r and rng.random() < 0.3:
            # A run of the lineage with no ledger, between counted ones.
            kind = rng.choice(list(UNLEDGERED))
            dirs.append(_start(runs, f"{run}-x", dirs[-1].name, rows=UNLEDGERED[kind]))
            model.unledgered[f"{run}-x"] = kind
        first = not any(d.name in model.sent for d in dirs)
        d = _start(runs, run, dirs[-1].name if dirs else "", rows=(
            {"event": "request_limit_set", "limit": AUTHORIZED},) if first else ())
        dirs.append(d)
        model.sent[run] = model.said[run] = 0
        request_limit.configure(limit=None if rng.random() < 0.3 else 10_000, run_dir=d)
        for _ in range(rng.randint(0, 12)):
            op = rng.choice(["reported", "reported", "stopped", "unreported", "resent", "killed",
                             "takes", "other", "retry", "fallback"])
            if op in ("reported", "stopped", "unreported", "resent", "killed"):
                model.turn(run, d, op)
            elif op == "takes":
                model.takes(run, rng.randint(1, 4))
            elif op == "other":
                model.takes(run, rng.randint(1, 3), other_process=d)
            elif op == "retry":
                # A transient failure (reported), then the same call again.
                model.turn(run, d, "reported")
                model.turn(run, d, rng.choice(["reported", "stopped"]))
            else:
                # The plan route's turn stopped at its limit, then the call
                # moved to a backup on API keys: its proxy's takes.
                model.turn(run, d, rng.choice(["reported", "unreported"]))
                model.takes(run, rng.randint(1, 3))
        if rng.random() < 0.5:
            model.turn(run, d, "killed")
        request_limit.reset()                       # the process ends, killed or not
        _check(dirs, model)


# Checks plan_role.turn_requests over random turns: as reported for a turn that ended by
# itself, one more within what it held for one Haskap stopped, and None when nothing was
# reported.
@pytest.mark.parametrize("seed", range(30))
def test_a_turn_is_settled_at_least_at_what_it_reported_and_a_stopped_one_one_more(seed):
    rng = random.Random(seed)
    stop = rng.choice([None, {"status": "interrupted"}, {"error": {"code": "haskapTimeout"}},
                       {"error": {"code": "haskapRuntimeExited"}}, {"error": {"code": "claude_refusal"}}])
    turns = [{"status": rng.choice(["completed", "failed"]), "requests": rng.randint(0, 6)}
             for _ in range(rng.randint(0, 3))]
    if turns and stop is not None:
        turns[-1] = {**turns[-1], "status": "failed", **stop}
    granted = rng.choice([None, "plain", "held"])
    n = rng.randint(1, 12)
    g = None if granted is None else request_ledger.Grant(n, "r")
    if g is not None:
        g.held = n + (rng.randint(0, 3) if granted == "held" else 0)
    single = len(turns) == 1 and rng.random() < 0.5
    out, late = (turns[0], []) if single else (None, turns)
    got = plan_role.turn_requests(out, late, g)
    said = plan_role.reported_requests(out, late)
    if not turns:
        assert got is None and said is None
        return
    assert said == sum(t["requests"] for t in turns) and got >= said
    stopped = turns[-1].get("status") == "interrupted" or (turns[-1].get("error") or {}).get(
        "code") in ("haskapTimeout", "haskapRuntimeExited")
    if not stopped:
        assert got == said
    elif g is None:
        assert got == said + 1
    else:
        assert got == min(said + 1, max(said, g.held))
