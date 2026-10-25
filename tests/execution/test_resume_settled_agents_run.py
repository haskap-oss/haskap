# tests/execution/test_resume_settled_agents_run.py
# Purpose: Checks end to end that a resume's start checks require a usable connection only for
#   the agents that may still make a request, not for agents whose every call is answered from
#   the records.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs on stand-ins (tests/support/recovery_run_world.py: the command a run uses, the real
# sandbox, broker, egress proxy and UI server, the real pinned Claude Code as the GLM Coding
# Plan against the stand-in Z.ai endpoint, and the Kimi Platform, OpenAI and Anthropic APIs on
# stand-ins). The test engineer finishes on the GLM Coding Plan; the first round's change is
# sent back, and in the second (last) round the builder's Kimi key is refused, so the run pauses with
# its work saved. Then the GLM Coding Plan reaches its usage limit with no reset time and a
# corrected Kimi key is saved. While the reviewers' OpenAI connection is refused, the page
# and the terminal refuse the resume for that reason and nothing starts; once it works, the
# page offers Retry now, says the test engineer needs no connection, and the terminal
# resume finishes the run without sending anything to the GLM Coding Plan. Needs the pinned
# Claude Code and a sandbox (marked `toolchain`).

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from harness.runtime import confine
from tests.support import glm_coding_fixture
from tests.support import recovery_run_world as rrw

pytestmark = [pytest.mark.toolchain, pytest.mark.slow, glm_coding_fixture.needs_claude(),
              pytest.mark.skipif(not rrw.CAN, reason=f"no sandbox here: {rrw.WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

TESTS = ("from src.paginate import total_pages\n\n\n"
         "def test_an_empty_list_has_no_pages():\n"
         "    assert total_pages([], 2) == 0\n\n\n"
         "def test_a_partial_last_page_counts():\n"
         "    assert total_pages([1, 2, 3], 2) == 2\n")
WRITE = ("mkdir -p tests && echo " + base64.b64encode(TESTS.encode()).decode()
         + " | base64 -d > tests/test_acceptance.py")
ANSWER = {"tests": [
    {"test_id": "tests/test_acceptance.py::test_an_empty_list_has_no_pages",
     "file": "tests/test_acceptance.py", "covers": "an empty list has no pages",
     "expectation": "total_pages([], 2) == 0"},
    {"test_id": "tests/test_acceptance.py::test_a_partial_last_page_counts",
     "file": "tests/test_acceptance.py", "covers": "1. total_pages([1,2,3], 2) == 2",
     "expectation": "a partial page counts"}], "untestable": []}


# Stand-in GLM Coding Plan answers: the test engineer first writes TESTS through the terminal
# tool, then reports ANSWER; any other role on the plan gets a minimal answer.
def plan_answers_for_the_test_engineer(body: dict, n: int):
    from tests.support.claude_standin import acted, answer_schema, minimal

    schema = answer_schema(body)
    if "untestable" not in set(schema.get("properties") or {}):
        return {"structured": minimal(schema)}
    if not acted(body):
        return {"tool": "mcp__haskap__terminal", "input": {"command": WRITE}}
    return {"structured": minimal(schema, value=ANSWER)}


# Returns: a stand-in Kimi script for the builder that asks for the fix command, then
# reports it done and switches the accepted key to API_NEW, so later requests on the old key
# are refused.
def revoked_after_round_one(srv):
    from tests.support.model_recorder import FIX

    # One builder turn: the fix while no tool result is present, else the report.
    def script(body: dict):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            return {"tool_call": ("terminal", {"command": FIX})}
        srv.key = rrw.API_NEW
        return {"tool_call": ("finish", {"message": "done", "implemented": True,
                                         "what_changed": "ceiling division",
                                         "test_added": "test_a_partial_last_page_counts"})}

    return script


# Returns: every record in the run's audit.jsonl.
def audit_of(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns: the run's audit records whose event is `name`.
def events(run: Path, name: str) -> list[dict]:
    return [e for e in audit_of(run) if e["event"] == name]


# Calls the UI server at `path`: a GET without `body`, else a POST. Returns: the JSON answer.
def api(ui, path: str, body: dict | None = None) -> dict:
    from tests.support import github_world as gw

    return gw.get(ui, path) if body is None else gw.post(ui, path, body)[1]


# Builds the v4 definition: the test engineer on the GLM Coding Plan alone, the builder and
# documentation on the Kimi API, the architecture reviewer on Claude and the rest on OpenAI; the
# allowance approved, a $3 run budget and two rounds.
# Returns: the canonical definition. Errors: AssertionError if the parameters do not check.
def definition(w: rrw.RunWorld) -> dict:
    import contextlib

    from harness.workflow import v4
    from tests.support.demo_scenarios import CLAUDE, GLM_PLAN, OPENAI

    with contextlib.chdir(w.work):
        params = v4.build_parameters(w.cfg, ["prepare", "test-design", "implement", "independent-review"],
                                     builders=1)
        for slot, a in params["agents"].items():
            a["chain"] = [CLAUDE if slot == "design-reviewer" else OPENAI]
        te = [s for s, a in params["agents"].items() if a.get("profile") == "test-engineer"]
        assert te, sorted(params["agents"])
        params["agents"][te[0]]["chain"] = [GLM_PLAN]
        params["agents"]["builder-a"]["chain"] = [rrw.API]
        # Documentation builds the change with the builder: of its family.
        params["agents"]["documentation"]["chain"] = [rrw.API]
        params["allowance_approved"] = True
        params["run_usd"] = 3.0
        params["max_rounds"] = 2
        problems = v4.check_parameters(params, w.cfg, w.config_path)
        assert not problems, [(p.path, p.message) for p in problems]
        return v4.canonical(params, w.cfg, w.config_path)


# A recovery RunWorld scripted for this scenario: the plan answers as the test engineer, the
# reviewers send the first round back, and the builder's key is revoked after its first
# report.
# Closed after the test.
@pytest.fixture
def world(tmp_path, monkeypatch):
    w = rrw.RunWorld(tmp_path, monkeypatch, plan_revoked_mid_turn=False, api_accepts="old")
    w.plan.reply = plan_answers_for_the_test_engineer
    # The first round's change is sent back; the builder's key is revoked after
    # its first report, so the second round's first request is refused.
    w.recorder.script.scenario = "block"
    w.api.script = revoked_after_round_one(w.api)
    try:
        yield w
    finally:
        w.close()


# Records a usage limit with no reset time on the GLM Coding Plan route and asserts it reads
# as limited.
def _glm_at_its_limit():
    from harness.providers import accounts
    from harness.subscription import classify

    got = accounts.record_limit("glm-coding", kind=classify.EXHAUSTED,
                                label="Plan usage limit reached", reset_at=None,
                                model="glm-5.3", code="stand_in_limit", read_usage=False)
    assert got is not None
    assert accounts.routes()["glm-coding"].state == "limited"


# Records an OpenAI API outcome, a balance refusal when `refused`, else a completed call, and
# asserts the OpenAI entry's availability follows.
def _openai(refused: bool):
    from harness.providers import accounts, availability
    from harness.subscription import classify
    from tests.support.demo_scenarios import OPENAI

    accounts.api_outcome("openai", OPENAI["model"], completed=not refused,
                         failure=classify.Failure(classify.EXHAUSTED, "Your credit balance is too low",
                                                  None, "insufficient_quota", None)
                         if refused else None)
    assert availability.of(OPENAI)["available"] is (not refused)


# With the test engineer settled on a plan at its limit, the resume is refused only while a
# remaining agent's connection is refused, and otherwise finishes with the test engineer's
# answer replayed and no request to the plan.
def test_a_resume_needs_connections_only_for_the_agents_that_make_requests(world, monkeypatch):
    d = definition(world)
    te_id = next(a for a, v in d["parameters"]["agents"].items() if v["profile"] == "test-engineer")
    out, _code, run = world.run(d)

    # ---- the origin: the test engineer finished on the plan, the builder paused
    [outcome] = events(run, "ticket_outcome")
    assert outcome["status"] == "paused_limit", out[-3000:]
    te_calls = [e for e in events(run, "plan_call") if e["role"] == "test_engineer"]
    assert te_calls and all(e["outcome"] == "ok" and e["route"] == "glm-coding" for e in te_calls), \
        te_calls
    [tests] = events(run, "acceptance_tests")
    assert tests["files"] and not tests.get("rejected"), tests
    asked_on_plan = len(world.plan.messages_requests())
    assert asked_on_plan >= 2

    assert {e.get("round") for e in events(run, "round_start")} == {1, 2}, "paused in the last round"
    world.recorder.script.scenario = "pass"
    # ---- the plan reaches its limit, with no reset time
    _glm_at_its_limit()
    # The builder's connection is put right.
    from harness.runtime import provider_keys

    provider_keys.save(rrw.API_ROUTE, rrw.API_NEW)
    ui = world.server(monkeypatch)

    # ---- the reverse: the remaining work's connection is refused too
    _openai(refused=True)
    live = api(ui, f"/api/run/{run.name}/live")
    retry = live["continuation"]["recovery"]["actions"]["retry"]
    assert retry["enabled"] is False, retry
    assert "cannot start" in retry["reason"] and "GLM" not in retry["reason"], retry
    assert "Security reviewer" in retry["reason"] or "Coordinator" in retry["reason"], retry
    refused = api(ui, f"/api/run/{run.name}/continuation", {"action": "retry", "key": "rv-1"})
    assert refused["ok"] is False and not world.state.started
    said, code = world.exec_any([*world.base(), "resume", "--continue-on-plan",
                                 "--new-run-id", "run-refused", run.name])
    assert code == 2 and "cannot start" in said and "GLM Coding Plan is at its usage limit" \
        not in said.split("not resuming:")[-1], said[-2000:]
    assert not (world.runs / "run-refused" / "audit.jsonl").exists() or not [
        e for e in audit_of(world.runs / "run-refused") if e["event"] == "role_started"]
    assert len(world.plan.messages_requests()) == asked_on_plan

    # ---- the remaining work's connections work: the test engineer's limit does not matter
    _openai(refused=False)
    live = api(ui, f"/api/run/{run.name}/live")
    retry = live["continuation"]["recovery"]["actions"]["retry"]
    assert retry["enabled"] is True, retry
    # The page says which agents need a connection, and that the test engineer needs none.
    pv = live.get("resume_preview") or {}
    assert te_id in pv["no_route_needed"] and te_id not in pv["needs_routes"], pv
    assert {"builder-a", "security-reviewer", "coordinator"} <= set(pv["needs_routes"]), pv

    said, code = world.exec_any([*world.base(), "resume", "--continue-on-plan",
                                 "--new-run-id", "run-resumed", run.name], timeout=900)
    resumed = world.runs / "run-resumed"
    later = audit_of(resumed) if (resumed / "audit.jsonl").exists() else []
    assert code == 0, (code, said[-3000:], [(e["event"], e.get("detail") or e.get("status"))
                                             for e in later][-14:])
    said_lines = [x for x in said.splitlines() if x.startswith("No connection is needed for ")]
    assert said_lines and "Test engineer" in said_lines[0], said[:2000]
    [final] = [e for e in later if e["event"] == "ticket_outcome"]
    assert final["status"] == "awaiting_approval", [e["event"] for e in later][-12:]
    # The test engineer's answer was taken up from the records, on its own entry,
    # with no request; the plan at its limit was sent nothing.
    te = [e for e in later if e["event"] == "plan_call" and e["role"] == "test_engineer"]
    assert te and all(e["outcome"] == "replayed" and e["requests"] == 0 for e in te), te
    assert len(world.plan.messages_requests()) == asked_on_plan, "a request reached the plan"
    assert not [e for e in later if e["event"] == "chain_exhausted"]
    # The work that remained was done on its own connections.
    assert [e for e in later if e["event"] == "call_dispatched" and e["role"] == "builder"
            and e["round"] == 2 and e["route"] == rrw.API_ROUTE]
    assert [e for e in later if e["event"] == "build" and e["round"] == 2]
