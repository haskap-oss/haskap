# tests/loops/test_loop_science.py
# Purpose: Checks computational research in the loop engine on a small CPU-only
#   experiment with real recorded measurements.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/loops/test_loop_report_builds.py and tests/loops/test_loop_plan_path.py
#   import its helpers.
#
# The experiment asks whether median-of-three pivoting reduces quicksort's
# comparison count against first-element pivoting. On nearly sorted lists it does
# (completed); on random lists the preregistered falsification rule holds
# (negative_result, never completed). The preregistration is frozen before any
# experiment, the experiment is replicated with fresh seeds, and the
# interpreter's verdict is checked against the rule mechanically. A protocol
# needing a GPU ends before execution as an external blocker naming the
# requirement. Stand-in agents write the experiment code and answer the critique
# and the interpretation; every number comes from a real confined run.

from __future__ import annotations

import asyncio
import json

import pytest

from harness.loop import state
from tests.support import loop_world as lw

QS = r'''
import json, os, random, sys


def quicksort(xs, pivot):
    xs = list(xs)
    count = 0
    stack = [(0, len(xs) - 1)]
    while stack:
        lo, hi = stack.pop()
        if lo >= hi:
            continue
        if pivot == "median3":
            mid = (lo + hi) // 2
            trio = sorted([(xs[lo], lo), (xs[mid], mid), (xs[hi], hi)])
            p_at = trio[1][1]
            count += 3
        else:
            p_at = lo
        xs[lo], xs[p_at] = xs[p_at], xs[lo]
        p = xs[lo]
        i = lo + 1
        for j in range(lo + 1, hi + 1):
            count += 1
            if xs[j] < p:
                xs[i], xs[j] = xs[j], xs[i]
                i += 1
        xs[lo], xs[i - 1] = xs[i - 1], xs[lo]
        stack.append((lo, i - 2))
        stack.append((i, hi))
    return xs, count


def data(kind, n, rng):
    if kind == "nearly":
        xs = list(range(n))
        for _ in range(n // 50):
            a, b = rng.randrange(n), rng.randrange(n)
            xs[a], xs[b] = xs[b], xs[a]
        return xs
    return [rng.random() for _ in range(n)]


kind = sys.argv[1]
rng = random.Random(int(os.environ["HASKAP_SEED"]))
xs = data(kind, 400, rng)
_, first = quicksort(xs, "first")
_, med = quicksort(xs, "median3")
json.dump({"ratio": med / first, "first": first, "median3": med},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''

LOOP = """
start: design
states:
  design: {action: build, agent: investigator, schema: PreregistrationOut, next: [{else: critique}]}
  critique:
    action: evaluate
    agent: critic
    schema: CritiqueOut
    next:
      - {if: critique_accepted, to: freeze}
      - {if: design_revisions_left, to: design}
      - {else: exhausted}
  freeze: {action: check, check: preregistration_freeze, next: [{if: envelope_exceeded, to: blocked}, {else: baseline}]}
  baseline: {action: measure, purpose: baseline, next: [{else: experiment}]}
  experiment: {action: measure, purpose: candidate, iteration: true, next: [{else: replicate}]}
  replicate: {action: measure, purpose: replication, next: [{else: interpret}]}
  interpret: {action: evaluate, agent: interpreter, schema: InterpretationOut, next: [{else: rule}]}
  rule:
    action: check
    check: interpretation_vs_rule
    next:
      - {if: "verified & supported & replicated", to: report}
      - {if: verified, to: negative_report}
      - {if: repairs_left, to: interpret}
      - {else: exhausted}
  report: {action: report, next: [{else: done}]}
  negative_report: {action: report, next: [{else: negative}]}
  done: {action: end, outcome: completed}
  negative: {action: end, outcome: negative_result}
  exhausted: {action: end, outcome: resources_exhausted}
  blocked: {action: end, outcome: external_blocker}
success: [verified, supported, replicated]
"""
ROLES = [{"key": "investigator", "profile": "builder", "role": "builder"},
         {"key": "critic", "profile": "evaluator", "role": "evaluator"},
         {"key": "interpreter", "profile": "evaluator", "role": "evaluator"}]


# Returns a preregistration for H1 (falsified if ratio >= 0.5) with the `kind`
# condition, five seeds, and compute limits; `compute` adds limits such as a GPU.
def _prereg(kind: str, **compute) -> dict:
    return {"hypotheses": [{"id": "H1", "statement": "median-of-three needs fewer comparisons",
                            "prediction": "ratio well below 1",
                            "falsified_if": {"metric": "ratio", "op": ">=", "value": 0.5}}],
            "primary_metric": {"name": "ratio", "direction": "min",
                               "definition": "median3 comparisons / first-element comparisons"},
            "datasets": [],
            "protocol": {"conditions": [{"id": kind, "argv": ["python3", "exp/qs.py", kind]}],
                         "seeds": [0, 1, 2, 3, 4], "repeats": 1, "timeout_s": 120},
            "analysis_plan": "median ratio over seeds; H1 falsified if it is 0.5 or more",
            "compute": {"cpu_s": 60, "mem_mb": 256, **compute}}


# Runs the research LOOP with the quicksort experiment for `kind`, an accepting
# critique and the interpreter answering `verdict`.
# Returns: (outcome, audit log, agents).
def _run(tmp_path, kind: str, verdict: str, **compute):
    repo = lw.make_repo(tmp_path, {"README.md": "experiments\n"})
    agents = lw.Standin(repo, builds={"design": [lw.write({"exp/qs.py": QS})]},
        calls={"design": [lw.described(_prereg(kind, **compute), "exp/qs.py")],
               "critique": [{"verdict": "accept", "issues": []}],
               "interpret": [{"hypotheses": [{"id": "H1", "verdict": verdict}], "limitations": [],
                              "claims": []}]})
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES,
                                                       blueprint="computational-research"),
                                       ticket_=lw.ticket(criteria=())))
    return out, log, agents


# Checks that nearly sorted lists give ratios below 0.5 on the five seeds and
# their replication seeds, the first measurement's raw output and environment are
# kept, the preregistration was frozen before the first experiment, records verify
# it, and the report says H1 supported.
def test_nearly_sorted_lists_support_the_hypothesis_with_replicated_measurements(tmp_path):
    out, log, _ = _run(tmp_path, "nearly", "supported")
    ms = lw.lines(log, "measurement")
    exp = [m for m in ms if m["purpose"] == "candidate"]
    rep = [m for m in ms if m["purpose"] == "replication"]
    assert [m["seed"] for m in exp] == [0, 1, 2, 3, 4]
    assert [m["seed"] for m in rep] == [1000, 1001, 1002, 1003, 1004]
    assert all(m["exit_code"] == 0 and 0 < m["metrics"]["ratio"] < 0.5 for m in exp + rep)
    # The first measurement's raw output and environment are kept.
    for m in exp[:1]:
        raw = log.dir / m["raw_ref"]
        assert json.loads((raw / "metrics.json").read_text())["ratio"] == m["metrics"]["ratio"]
        assert json.loads((raw / "env.json").read_text())["cpu"] is not None
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and out.status == "awaiting_review"
    doc = state.latest(log.dir)
    # Frozen before the first experiment: the preregistration's version precedes it.
    first_exp_version = min(d["state_version"] for d in lw.lines(log, "loop_decision")
                            if d["from_state"] == "experiment")
    assert doc["facts"]["prereg_frozen_at"] < first_exp_version
    ver = {e["requirement_id"]: e["by"] for e in lw.lines(log, "ledger_verified")
           if e["status"] == "verified"}
    assert ver["P-preregistered"] == ver["P-replicated"] == "haskap:records"
    report = json.loads((log.dir / "loop" / "report.json").read_text())
    assert report["hypotheses"] == {"H1": "supported"}
    assert len(report["measurements"]) == len(ms)


# Checks that random lists give ratios of 0.5 or more and the loop ends as a
# negative result naming H1 not_supported, not as ready for approval.
def test_random_lists_are_a_valid_negative_result_never_completion(tmp_path):
    out, log, _ = _run(tmp_path, "random", "not_supported")
    exp = [m for m in lw.lines(log, "measurement") if m["purpose"] == "candidate"]
    assert all(m["metrics"]["ratio"] >= 0.5 for m in exp)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "negative_result" and "H1 not_supported" in end["detail"]
    assert out.status == "awaiting_review"
    assert out.status not in ("ready_for_pr", "awaiting_approval")


# Checks that a "supported" interpretation the rule contradicts is a finding, is
# asked again, and the loop does not complete.
def test_an_interpretation_that_contradicts_the_rule_is_sent_back(tmp_path):
    # The interpreter says "supported" on random lists; the rule says otherwise.
    _out, log, agents = _run(tmp_path, "random", "supported")
    finding = [f for f in lw.lines(log, "ledger_finding") if "the rule gives not_supported" in f["detail"]]
    assert finding
    assert sum(1 for m in agents.made if m == ("call", "interpret")) >= 2
    assert lw.lines(log, "loop_outcome")[-1]["kind"] != "completed"


# Checks that a protocol needing a 16 GB GPU runs no measurement and ends as an
# external blocker naming the requirement.
def test_a_protocol_beyond_the_local_envelope_is_blocked_before_running(tmp_path):
    out, log, _ = _run(tmp_path, "nearly", "supported", gpu=True, gpu_mem_gb=16)
    assert not lw.lines(log, "measurement")
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "needs a GPU with ≥ 16 GB" in end["detail"]
    assert out.status == "blocked_external"


# Checks that a design the critic always sends back is built twice (one revision)
# and the loop ends resources_exhausted.
@pytest.mark.parametrize("bad", ["design_revisions"])
def test_a_design_never_accepted_ends_within_its_revisions(tmp_path, bad):
    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    agents = lw.Standin(repo, builds={"design": [lw.write({"exp/qs.py": QS})]},
                        calls={"design": [lw.described(_prereg("nearly"), "exp/qs.py")],
                               "critique": [{"verdict": "revise", "issues": [
                            {"id": "I1", "severity": "blocking", "detail": "no power analysis"}]}]})
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=lw.phase(LOOP, roles=ROLES, bounds={bad: 1},
                                                       blueprint="computational-research"),
                                       ticket_=lw.ticket(criteria=())))
    assert sum(1 for m in agents.made if m == ("build", "design")) == 2
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "resources_exhausted"
