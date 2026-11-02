# tests/providers/test_model_requests.py
# Purpose: Checks what leaves the machine for every role, recorded where the
#   provider's API would receive it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Three real `harness` processes (a spec conversation, a run from an objective
# whose change adds a dependency, and a run every review blocks) go through
# their production path: the stage writes the task, run_role builds the agent
# through the factory, the SDK runs the conversation, litellm formats the
# request and the egress proxy forwards it. The only substitution is the
# proxy's upstream (proxy.UPSTREAM), a local recorder
# (tests/support/model_recorder.py) instead of the provider. Between them the
# three reach all ten roles, on both APIs the configured models use (Anthropic
# Messages and OpenAI Responses), over more than one turn each. For every
# request the tests check that the system text carries exactly one role's full
# instructions, once, in the system position; the tools are the role's own;
# `finish` carries the role's response schema; the task the stage wrote is the
# one delivered; and the instructions are still there on later turns.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.agents import schemas
from harness.agents.prompts import _ROLE_PROMPTS
from harness.agents.roles import role_instructions
from harness.models import DOCS_ONLY_ROLES, READ_ONLY_ROLES, TOOL_LESS_ROLES, Role
from harness.runtime import confine, sandbox
from tests.support.model_recorder import TICKET, WRAPPER, Recorder, Script
from tests.support.standin import seed_github, write_config

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SCHEMA = {Role.SPEC: schemas.SpecOut, Role.PLANNER: schemas.PlanOut,
          Role.RND_COMPARE: schemas.CompareOut, Role.BUILDER: schemas.BuilderOut,
          Role.SECURITY_REVIEWER: schemas.VerdictOut,
          Role.ARCHITECTURE_REVIEWER: schemas.VerdictOut,
          Role.SYNTHESIZER: schemas.SynthesisOut, Role.ESCALATION: schemas.EscalationOut,
          Role.DEPENDENCY_CHECK: schemas.DependencyOut,
          Role.DOCUMENTATION: schemas.DocumentationOut}


# Returns the tool names the role should be offered under a run's saved
# definition: its declared web tools held to the run's search permission, plus
# the fixed tools of its role class.
def _tools(role: Role, definition: dict | None) -> set[str]:
    from harness.research import search_policy
    from harness.research.run import web_tools_by_role

    # The web tools the role's profile declares (the catalogue), held to the
    # search permission its run kept, and no others.
    web = set(web_tools_by_role(definition).get(role.value, ()))
    kept = search_policy.persisted(definition)
    if kept is not None:
        web = set(kept.web_for(web, role=role.value))
        # The Dependency check here judges an added dependency (the deps run):
        # under Auto it searches for the release information.
        if role is Role.DEPENDENCY_CHECK and search_policy.dependency_auto(
                kept, definition["parameters"], None, role.value):
            web |= {"web_search"} | ({"fetch_url"} if kept.allows("fetch_url", role=role.value)
                                     else set())
    # The other non-Documentation profiles in these runs offer the download tool.
    if role not in (Role.DOCUMENTATION, Role.SPEC, Role.PLANNER, Role.RND_COMPARE,
                    Role.DEPENDENCY_CHECK, Role.SYNTHESIZER):
        web |= {"download"}
    if role in TOOL_LESS_ROLES:
        return {"finish"} | web
    declared = _declared(role)
    if role is Role.SPEC:
        # The Task Planner may also send its repository reader (the delegate tool).
        return {"file_editor", "inspect_archive", "delegate", "finish"} | declared | web
    if role in READ_ONLY_ROLES:
        # Research reads the repository too, and keeps its web tools.
        return {"file_editor", "inspect_archive", "finish"} | declared | web
    if role in DOCS_ONLY_ROLES:
        # Text in and out: no task list or archive reader (harness.agents.roles).
        return {"terminal", "file_editor", "think", "finish"} | declared
    return ({"terminal", "file_editor", "inspect_archive", "task_tracker", "think", "finish"}
            | declared)


# The names of the developer, document, data and chart tools the role's built-in profile lists
# in the catalogue (harness/catalog/profiles), the document reader only where the document
# readers are installed.
_DECLARED = {"test_runner": "run_tests", "code_search": "code_search",
             "git_history": "git_history", "data_query": "query_data", "charts": "make_chart",
             "documents": "read_document"}


# Returns: _DECLARED's names for the tools role's profile lists.
def _declared(role: Role) -> set[str]:
    from harness import catalog
    from harness.documents import runtime as doc_runtime
    from harness.runtime.role_setup import profile_for_call

    profile = catalog.catalog().profiles.get(profile_for_call(role))
    ready = doc_runtime.preflight(probe=False)["state"] == "ready"
    return {_DECLARED[t] for t in (profile.tools if profile is not None else ())
            if t in _DECLARED and (t != "documents" or ready)}


# Seeds a GitHub stand-in repository, then runs the spec conversation, the
# dependency run and the blocked run through the recorder; yields the recorded
# requests, each process's output, the temporary folder and the loaded
# configuration. Module scope.
@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    from harness.config import load_config
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FULL, git

    tmp = tmp_path_factory.mktemp("requests")
    recorder = Recorder(Script())
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("XDG_DATA_HOME", str(tmp / "data"))
            mp.setenv("XDG_CONFIG_HOME", str(tmp / "config"))
            mp.setenv("XDG_STATE_HOME", str(tmp / "state"))
            _bare, git_base = seed_github(tmp)
            # A manifest the change can add to, so the dependency check runs.
            (tmp / "seed" / "requirements.txt").write_text("pytest\n")
            git(tmp / "seed", "add", "-A")
            git(tmp / "seed", "commit", "-qm", "requirements")
            git(tmp / "seed", "push", "-q", "origin", "main")
            clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
        config_path = write_config(tmp, modes=True)
        (tmp / "tickets").mkdir()
        script = tmp / "recorded_harness.py"
        script.write_text(WRAPPER.format(root=str(ROOT)))
        env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
               "ANTHROPIC_API_KEY": "sk-recorder-not-a-key", "OPENAI_API_KEY": "sk-recorder-not-a-key",
               "XDG_DATA_HOME": str(tmp / "data"), "XDG_CONFIG_HOME": str(tmp / "config"),
               "XDG_STATE_HOME": str(tmp / "state"), "HASKAP_TEST_PROVIDER": recorder.url}
        base = [sys.executable, str(script), "--config", str(config_path), "--mode", "trial",
                "--tickets-root", str(tmp / "tickets"), "--repo", str(clone)]

        # Runs one `harness` command through the recording wrapper with the recorder
        # set to `scenario`; saves and returns its combined output.
        def harness(*argv, scenario):
            recorder.script.scenario = scenario
            if argv[:1] == ("run",):
                # The person's approval to spend on the team's paid API routes.
                from tests.support.standin import spending_approval

                argv = (*argv, *spending_approval(config_path, mode="trial"))

            done = subprocess.run([*base, *argv], cwd=tmp, env=env, capture_output=True,
                                  text=True, timeout=900, check=False, stdin=subprocess.DEVNULL)
            (tmp / f"out-{argv[0]}-{scenario}.txt").write_text(done.stdout + done.stderr)
            return done.stdout + done.stderr

        outs = {
            "spec": harness("spec", "Pagination drops the last partial page.", scenario="pass"),
            "deps": harness("run", "Pagination drops the last partial page.",
                            scenario="deps"),
        }
        # Its own ticket, not the spec's: every run is made whatever the others did.
        ticket = tmp / "T-1.md"
        ticket.write_text(
            "# T-1: total_pages drops the final partial page.\n\n"
            "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
            f"## Problem\n\n{TICKET['problem']}\n\n"
            "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
            f"## Definition of done\n\n{TICKET['definition_of_done']}\n\n## Notes\n\n(none)\n")
        outs["block"] = harness("run", "--ticket", str(ticket), scenario="block")
        yield {"requests": list(recorder.requests), "outs": outs, "tmp": tmp,
               "config": load_config(config_path, mode="trial")}
    finally:
        recorder.close()


# Returns the run folders under tmp/runs that hold an audit.jsonl, sorted.
def _runs(tmp: Path) -> list[Path]:
    return sorted(p for p in (tmp / "runs").iterdir() if (p / "audit.jsonl").exists())


# Returns a run's audit records as dicts.
def _audit(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# The runs reached approval and escalation as scripted, each recorded that its
# agents got their instructions, no post-run invariant failed, and the proxy
# found the role's instructions in every request it forwarded, including a
# specialist's.
def test_the_runs_went_through_the_recorder_and_ended_as_scripted(recorded):
    runs = {_audit(r)[0]["event"]: r for r in _runs(recorded["tmp"])}
    outcomes = [e["status"] for r in _runs(recorded["tmp"]) for e in _audit(r)
                if e["event"] == "ticket_outcome"]
    tail = {k: v[-2500:] for k, v in recorded["outs"].items()}
    assert "awaiting_approval" in outcomes, tail
    assert any(o.startswith("escalated") for o in outcomes), tail
    assert "spec_start" in runs and "run_start" in runs
    # Each records that its agents were given their instructions.
    for run in _runs(recorded["tmp"]):
        assert _audit(run)[0]["role_instructions"] == "agent-context", run.name
    # Every call was the proxy's to forward: its log and the trace agree.
    roles: set[str] = set()
    for run in _runs(recorded["tmp"]):
        failed = [v["invariant"] for e in _audit(run) if e["event"] == "postrun_failed"
                  for v in e["violations"]]
        assert not failed, (run.name, failed)
        assert (run / "proxy.jsonl").exists(), run.name
        # And the proxy, which sees each request last, found the role's
        # instructions in every one it forwarded, every role's: a
        # specialist's (Documentation's) are checked like the pipeline's own.
        rows = [json.loads(x) for x in (run / "proxy.jsonl").read_text().splitlines()]
        assert rows and {r["instructions"] for r in rows} == {"present"}, run.name
        roles |= {r["role"] for r in rows}
    assert roles - {r.value for r in _ROLE_PROMPTS}, (
        "no specialist's call went through the proxy, so the runs do not show it", roles)


# Every recorded request carries exactly one role's instructions, once, in the
# system position, and no other role's.
def test_every_request_carries_one_role_s_instructions_once_in_the_system_position(recorded):
    config = recorded["config"]
    assert recorded["requests"]
    for req in recorded["requests"]:
        assert req.role is not None, ("no single role's instructions", req.system[:400])
        told = role_instructions(req.role, config)
        assert req.everything.count(told) == 1, (req.role, "instructions not exactly once")
        assert told in req.system, (req.role, "instructions outside the system position")
        for other, body in _ROLE_PROMPTS.items():
            if other is not req.role and body not in told:
                assert body not in req.everything, (req.role, "also carries", other)


# All ten roles were reached, on both the Anthropic and OpenAI APIs, each with
# a request after its first turn.
def test_every_role_was_reached_on_both_apis_over_more_than_one_turn(recorded):
    reqs = recorded["requests"]
    assert {r.role for r in reqs} == set(SCHEMA), sorted(r.value for r in {q.role for q in reqs})
    assert {r.provider for r in reqs} == {"anthropic", "openai"}
    for role in SCHEMA:
        later = [r for r in reqs if r.role is role and (r.tool_results or len(r.user) > 1)]
        assert later, f"{role.value}: no request after the first turn"


# Every request offers the role's own tools, and `finish` carries every field
# of the role's response schema plus "message".
def test_every_role_is_offered_its_own_tools_and_its_response_schema(recorded):
    from harness.workflow import definition as workflow_def

    # Each run's own team (its saved definition; a spec conversation has none).
    defs = [workflow_def.load_saved(run) for run in _runs(recorded["tmp"])]
    for req in recorded["requests"]:
        offered = [_tools(req.role, d) for d in defs if d is not None or req.role is Role.SPEC]
        assert set(req.tools) in offered, (req.role, sorted(req.tools), offered)
        finish = req.tools["finish"].get("properties") or {}
        # Every field the role's answer publishes (a field kept only to read
        # older answers is not offered to the model).
        want = set(SCHEMA[req.role].model_json_schema().get("properties") or {}) | {"message"}
        assert want <= set(finish), (req.role, sorted(want - set(finish)))


# The prompt each stage recorded is the task delivered; builders get the
# ticket's problem, reviewers the diff without a branch or a builder's model,
# the synthesizer the verdicts, the dependency check the added package and the
# spec the objective.
def test_the_task_each_stage_wrote_is_the_task_delivered(recorded):
    reqs, config = recorded["requests"], recorded["config"]
    for run in _runs(recorded["tmp"]):
        spans = [json.loads(x) for x in (run / "spans.jsonl").read_text().splitlines()]
        for sp in spans:
            if sp.get("tool_name") or not sp.get("prompt"):
                continue
            role = Role(sp["role"])
            assert any(sp["prompt"] in "\n".join(r.user) for r in reqs if r.role is role), \
                (run.name, role.value, sp["prompt"][:200])
    by = {role: [r for r in reqs if r.role is role] for role in SCHEMA}
    problem = "total_pages([1,2,3], 2) returns 1"
    assert all(problem in r.user[0] for r in by[Role.BUILDER])
    builder_models = {b.llm.model.split("/", 1)[1] for b in config.builders}
    for role in (Role.SECURITY_REVIEWER, Role.ARCHITECTURE_REVIEWER):
        for r in by[role]:
            task = "\n".join(r.user)
            assert "DIFF UNDER REVIEW" in task and "total_pages" in task
            # Reviewed blind: no branch, and no builder's model, in what it reads.
            assert "harness/" not in task and not any(m in task for m in builder_models)
    assert all("verdict" in "\n".join(r.user).lower() for r in by[Role.SYNTHESIZER])
    assert all("attrs" in r.user[0] for r in by[Role.DEPENDENCY_CHECK])
    assert all("Pagination drops the last partial page." in r.user[0] for r in by[Role.SPEC])
