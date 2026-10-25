# tests/loops/test_loop_ledger.py
# Purpose: Checks the requirement ledger in a running loop.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A worker saying "all done" is only a proposal; Haskap's run of the candidate's
# tests decides. A failed or unknown required item blocks completion, the worker
# gets premature_completion and a repair naming exactly the unmet ids, and after
# the repair the item verifies. Process requirements verify from execution
# records. A repeated identical attempt is not made, the stall is diagnosed, and
# the loop ends inside its bounds. Uses stand-in agents
# (tests/support/loop_world.py); the candidates' tests run for real on their
# commits.

from __future__ import annotations

import asyncio

from harness.loop import state
from tests.support import loop_world as lw

LOOP = """
start: build
states:
  build: {action: build, agent: builder, iteration: true, next: [{else: verify}]}
  verify:
    action: judge
    next:
      - {if: verified, to: done}
      - {if: "repairs_left & progress_made", to: repair}
      - {else: stuck}
  repair: {action: build, agent: builder, next: [{else: verify}]}
  done: {action: end, outcome: completed}
  stuck: {action: end, outcome: resources_exhausted}
success: [all_required_verified]
"""

BASE = {"README.md": "calc\n"}
ADD = '''
def add(a, b):
    return a + b
'''
TESTS = '''
from calc import add, mul


def test_add():
    """covers: AC1"""
    assert add(2, 3) == 5


def test_mul():
    """covers: AC2"""
    assert mul(2, 3) == 6
'''
STUB = ADD + '''

def mul(a, b):
    raise NotImplementedError
'''
REAL = ADD + '''

def mul(a, b):
    return a * b
'''
CRITERIA = ("add(a, b) returns the sum", "mul(a, b) returns the product")


# Runs LOOP with the calc criteria and new files calc.py and its tests.
# Inputs: `bounds` (popped from kw) sets the phase bounds; other keyword arguments
# go to loop_world.run_loop.
# Returns: (outcome, audit log).
def _run(tmp_path, agents, repo, **kw):
    return asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                   phase_=lw.phase(LOOP, bounds=kw.pop("bounds", {})),
                                   ticket_=lw.ticket(criteria=CRITERIA, new=("calc.py", "tests/test_calc.py")), **kw))


# Checks that an "All done" claim over a stub gives premature_completion and one
# repair for AC2 only, that AC2 fails then verifies by haskap:tests, and that only
# haskap: verifiers ever set a verified status.
def test_a_claimed_completion_with_a_failing_requirement_is_sent_back_for_exactly_that(tmp_path):
    repo = lw.make_repo(tmp_path, BASE)
    agents = lw.Standin(repo, builds={
        "build": [lw.saying(lw.write({"calc.py": STUB, "tests/test_calc.py": TESTS}),
                            completion={"claims_done": ["AC1", "AC2"]}, text="All done.")],
        "repair": [lw.write({"calc.py": REAL, "tests/test_calc.py": TESTS})],
    })
    out, log = _run(tmp_path, agents, repo)

    findings = lw.lines(log, "ledger_finding")
    premature = [f for f in findings if f["detector"] == "premature_completion"]
    assert premature and premature[0]["requirement_ids"] == ["AC2"], findings
    assert any(f["detector"] == "placeholder" for f in findings)
    repairs = lw.lines(log, "repair_requested")
    assert len(repairs) == 1 and repairs[0]["requirement_ids"] == ["AC2"]
    # AC1 was verified by Haskap's tests on the first candidate; AC2 failed there.
    ver = [(e["requirement_id"], e["status"], e["by"]) for e in lw.lines(log, "ledger_verified")]
    assert ("AC2", "failed", "haskap:tests") in ver
    assert ("AC2", "verified", "haskap:tests") in ver
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and out.status == "awaiting_approval"
    doc = state.latest(log.dir)
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    assert items["AC2"]["status"] == "verified" and items["AC2"]["verified"]["by"] == "haskap:tests"
    # The worker's "All done" never set a status.
    assert all(i["verified"].get("by", "").startswith("haskap:") for i in items.values()
               if i["status"] == "verified")


# Checks that a build answered as a real builder answers (a commit with no claim
# list and no "done" wording) claims its assigned items, so a stub is still
# premature completion for AC2.
def test_a_build_answered_as_a_real_builder_answers_claims_its_assignment(tmp_path):
    repo = lw.make_repo(tmp_path, BASE)
    agents = lw.Standin(repo, builds={
        "build": [lw.saying(lw.write({"calc.py": STUB, "tests/test_calc.py": TESTS}),
                            text="Added add and mul to calc.py, with tests.")],
        "repair": [lw.write({"calc.py": REAL, "tests/test_calc.py": TESTS})],
    })
    _out, log = _run(tmp_path, agents, repo)
    prem = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "premature_completion"]
    assert prem and prem[0]["requirement_ids"] == ["AC2"], lw.lines(log, "ledger_finding")


# Checks that a required item no test mentions stays unverified, blocks
# completion after its repair bound, and is reported as "no evidence".
def test_a_required_item_with_no_result_blocks_completion(tmp_path):
    # The candidate's tests never mention AC2: no evidence is not verified.
    repo = lw.make_repo(tmp_path, BASE)
    only_add = TESTS.split("def test_mul")[0]
    agents = lw.Standin(repo, builds={
        "build": [lw.saying(lw.write({"calc.py": REAL, "tests/test_calc.py": only_add}),
                            completion={"claims_done": ["AC1", "AC2"]})],
        "repair": [lw.write({"calc.py": REAL + "\n# again\n", "tests/test_calc.py": only_add})],
    })
    out, log = _run(tmp_path, agents, repo, bounds={"repairs_per_requirement": 1})
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] != "completed" and out.status != "awaiting_approval"
    doc = state.latest(log.dir)
    items = {i["id"]: i for i in doc["ledger"]["items"]}
    assert items["AC1"]["status"] == "verified"
    assert items["AC2"]["status"] in ("open", "proposed")
    prem = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "premature_completion"]
    assert prem and prem[0]["requirement_ids"] == ["AC2"] and "no evidence" in prem[0]["detail"]


# Checks that after one unchanged repair the next identical repair is not made
# (repeat_no_change), the stall is diagnosed as strategy or model output, and the
# loop ends resources_exhausted within its request count.
def test_repeating_the_same_failing_attempt_is_not_made_and_the_stall_is_diagnosed(tmp_path):
    repo = lw.make_repo(tmp_path, BASE)
    stub = lw.write({"calc.py": STUB, "tests/test_calc.py": TESTS})
    loop = LOOP.replace("      - {else: stuck}", "      - {else: diagnose}").replace(
        "  done: {action: end, outcome: completed}",
        "  diagnose: {action: check, check: diagnose, next: [{else: stuck}]}\n"
        "  done: {action: end, outcome: completed}")
    agents = lw.Standin(repo, builds={"build": [stub], "repair": [stub]})
    log_out = asyncio.run(lw.run_loop(
        tmp=tmp_path, repo=repo, agents=agents,
        phase_=lw.phase(loop, bounds={"repairs_per_requirement": 3, "iterations": 3}),
        ticket_=lw.ticket(criteria=CRITERIA, new=("calc.py", "tests/test_calc.py"))))
    _out, log = log_out
    builds = [m for m in agents.made if m[0] == "build"]
    # First build, one repair (different inputs: the findings) that changes
    # nothing and is sent back once; then the next repair would repeat the
    # failed one exactly: not made.
    assert len(builds) == 3, agents.made
    rep = [f for f in lw.lines(log, "ledger_finding") if f["detector"] == "repeat_no_change"]
    assert len(rep) == 1
    stall = lw.lines(log, "stall_diagnosed")
    assert stall and stall[-1]["cause"] in ("strategy", "model_output")
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "resources_exhausted"
    assert agents.requests <= 3 * 4


# Checks that P-replicated verifies from the replication measurement's record and
# P-delegated from the blueprint_condition event, by haskap:records, with no model
# asked; items with no record stay unverified.
def test_process_requirements_verify_from_execution_records(tmp_path):
    from harness.record import events

    repo = lw.make_repo(tmp_path, {"exp.py": (
        "import json, os\n"
        "json.dump({'v': 1.0}, open(os.path.join(os.environ['HASKAP_OUT'], 'metrics.json'), 'w'))\n")})
    loop = """
    start: run
    states:
      run: {action: measure, purpose: replication, iteration: true, next: [{else: check}]}
      check: {action: check, check: citations, next: [{else: done}]}
      done: {action: end, outcome: completed}
    success: [verified]
    """
    from harness.models import EvaluatorSpec

    t = lw.ticket(criteria=(), evaluator=EvaluatorSpec(command="python3 exp.py", metric="v",
                                                       repeats=1, files=("exp.py",)),
                  protected=("exp.py",))
    ph = lw.phase(loop, blueprint="computational-research", delegated=True)
    agents = lw.Standin(repo)
    runs = tmp_path / "runs"
    log = lw.audit_for(runs, "run-proc")
    log.record(events.BlueprintCondition(ticket_id=t.id, blueprint="computational-research",
                                         role="builder", stage="build", met=True))
    from harness.loop import engine as le

    asyncio.run(le.run(ticket=t, config=lw.Config(repo), config_path=tmp_path / "c",
                             stages=None, audit=log, run_id="run-proc", agents=agents, phases=[ph]))
    ver = {e["requirement_id"]: e for e in lw.lines(log, "ledger_verified") if e["status"] == "verified"}
    assert ver["P-replicated"]["by"] == "haskap:records"
    assert ver["P-delegated"]["by"] == "haskap:records"
    # What this machine has no record of (no preregistration, no interpretation) is not verified.
    assert not {"P-preregistered", "P-interpreted"} & set(ver)
    assert not agents.made          # nothing was asked of any model
