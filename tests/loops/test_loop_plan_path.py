# tests/loops/test_loop_plan_path.py
# Purpose: Checks a loop's Evaluator on the plan path: it reads the candidate it
#   judges, not the base, and can read its own run's records.
# Used by: pytest (scripts/run_tests.py collects it).
#
# * SdkAgents gives an evaluation a read-only snapshot of the commit it judges as
#   its workspace (as for a reviewer), and the request names that commit.
# * On the pinned Claude Code and the pinned Codex, a stand-in that behaves like
#   the real model (it reads through its tools, then calls run_records, then
#   answers) sees the candidate's file in that workspace, and run_records is
#   served to it although the Evaluator is a read-only role (pathguard).
# * The scoping holds: another run's records are refused.
# Stand-in providers only; the runtimes are the pinned ones.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.loop import calls
from harness.loop.schemas import CritiqueOut
from harness.models import Role
from tests.support import loop_world as lw
from tests.support.claude_standin import needs_claude_code
from tests.support.plan_standin import needs_codex

ROOT = Path(__file__).resolve().parents[2]
BASE = "def study():\n    return 'BASE-VERSION'\n"
CANDIDATE = "def study():\n    return 'CANDIDATE-VERSION'\n"


# Makes a repository whose main branch has the BASE study.py and a "cand" branch
# with the CANDIDATE version.
# Returns: (repo, candidate commit sha).
def _repo(tmp_path):
    repo = lw.make_repo(tmp_path, {"study.py": BASE})
    lw.git(repo, "checkout", "-q", "-b", "cand")
    (repo / "study.py").write_text(CANDIDATE)
    lw.git(repo, "commit", "-qam", "candidate")
    commit = lw.git(repo, "rev-parse", "HEAD")
    lw.git(repo, "checkout", "-q", "main")
    return repo, commit


# Writes state files for "run-loop" (OWN-RUN-STATE) and "run-other" (OTHER-RUN)
# under tmp_path/runs.
# Returns: the runs folder.
def _runs(tmp_path):
    runs = tmp_path / "runs"
    (runs / "run-loop" / "state").mkdir(parents=True)
    (runs / "run-loop" / "state" / "v000001.json").write_text(json.dumps({"goal": "OWN-RUN-STATE"}))
    (runs / "run-other" / "state").mkdir(parents=True)
    (runs / "run-other" / "state" / "v000001.json").write_text(json.dumps({"goal": "OTHER-RUN"}))
    return runs


# Builds SdkAgents on the committed config and asks for the evaluator workspace of
# a critique request on `commit`.
# Returns: (config, workspace path).
def _snapshot(tmp_path, repo, commit):
    from harness.config import load_config

    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"repo_path": str(repo), "runs_root": tmp_path / "runs",
                "snapshot_root": str(tmp_path / "snapshots")})
    agents = calls.SdkAgents(ticket=lw.ticket(), config=config, config_path=ROOT / "config/pipeline.yaml",
                             run_id="run-loop", resumed_from="", audit=None, ledger=None, tracer=None,
                             stages=None, team=None, roles={})
    req = calls.CallRequest(agent="critic", role="evaluator", schema="CritiqueOut", message="m",
                            identity="i", state="critique", iteration=1, commit=commit,
                            candidate_id="candidate-a-b1")
    return config, agents._workspace(req, "evaluator")


# Checks that the evaluator workspace holds the candidate's file without .git and
# leaves the base untouched, while a request with no commit gets the working copy.
def test_an_evaluation_reads_a_snapshot_of_the_commit_it_judges(tmp_path):
    repo, commit = _repo(tmp_path)
    _config, ws = _snapshot(tmp_path, repo, commit)
    assert (ws / "study.py").read_text() == CANDIDATE
    assert (repo / "study.py").read_text() == BASE           # the base is untouched
    assert not (ws / ".git").exists()
    # Without a commit (a lead's questions, an extraction): the working copy.
    agents = calls.SdkAgents(ticket=lw.ticket(), config=_config, config_path=ROOT, run_id="r",
                             resumed_from="", audit=None, ledger=None, tracer=None, stages=None,
                             team=None, roles={})
    plain = calls.CallRequest(agent="lead", role="rnd_compare", schema="QuestionsOut",
                              message="m", identity="i", state="decompose", iteration=0)
    assert agents._workspace(plain, "research") == Path(str(repo))


# Checks that the critique is asked on the design's commit (not the run base), the
# context_supplied record names it, and the design answer came from a call on it.
def test_the_engine_names_the_commit_an_evaluation_saw(tmp_path):
    from tests.loops.test_loop_science import LOOP, QS, ROLES, _prereg

    repo = lw.make_repo(tmp_path, {"README.md": "x\n"})
    seen = []

    # Stand-in critic: records the request's commit and accepts.
    def critic(req):
        seen.append(req.commit)
        return {"verdict": "accept", "issues": []}

    agents = lw.Standin(repo, builds={"design": [lw.write({"exp/qs.py": QS})]},
                        calls={"design": [lw.described(_prereg("nearly"), "exp/qs.py")],
                               "critique": [critic],
                               "interpret": [{"hypotheses": [{"id": "H1", "verdict": "supported"}],
                                              "limitations": [], "claims": []}]})
    _out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                        phase_=lw.phase(LOOP, roles=ROLES,
                                                        blueprint="computational-research"),
                                        ticket_=lw.ticket(criteria=())))
    [design] = [c for c in lw.lines(log, "context_supplied") if c["agent"] == "critic"] or [None]
    built = [m for m in agents.made if m == ("build", "design")]
    assert built and seen and seen[0] and seen[0] != agents.run_base
    assert design is not None and design["commit"] == seen[0]
    # The design's structured answer came from a call on its own commit.
    asked = [r for r in agents.seen if isinstance(r, calls.CallRequest) and r.state == "design"]
    assert asked and asked[0].commit == seen[0]


# Proves that pathguard, for a read-only role, allows run_records list, read and
# find while still refusing the terminal (exit 2).
def test_read_only_roles_may_use_run_records_through_the_guard():
    env = dict(os.environ, HARNESS_CONFIG=str(ROOT / "config/pipeline.yaml"), HARNESS_READ_ONLY="1",
               OPENHANDS_SUPPRESS_BANNER="1")

    # Runs `python -m harness.runtime.pathguard` on one PreToolUse event and returns
    # the completed process.
    def guard(tool, tool_input):
        return subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"],
                              input=json.dumps({"event_type": "PreToolUse", "tool_name": tool,
                                                "tool_input": tool_input, "working_dir": str(ROOT)}),
                              capture_output=True, text=True, cwd=ROOT, env=env, check=False)

    for args in ({"command": "list", "prefix": "state/"},
                 {"command": "read", "ref": "rec:state/v000001.json"},
                 {"command": "find", "text": "goal"}):
        assert guard("run_records", args).returncode == 0, args
    # Still read-only for everything else.
    assert guard("terminal", {"command": "ls"}).returncode == 2


# ------------------------------------------------------------------ the pinned runtimes

# Returns (config, evaluator workspace on the candidate's snapshot, records handle
# for run-loop), as SdkAgents.call gives them.
def _world(tmp_path):
    from harness.context import records_tool

    repo, commit = _repo(tmp_path)
    runs = _runs(tmp_path)
    config, ws = _snapshot(tmp_path, repo, commit)
    return config, ws, records_tool.register(runs / "run-loop", runs)


# Runs the Evaluator through plan_role.run_role_on_plan on `provider` with the
# workspace and records handle.
# Returns: (structured answer, decoded hook log lines).
def _ask(tmp_path, config, ws, handle, provider):
    from harness.config import ModelSpec
    from harness.subscription import plan_role

    model = "anthropic/claude-sonnet-5" if provider == "claude-code" else "openai/gpt-5.6-terra"
    out, _conv = asyncio.run(plan_role.run_role_on_plan(
        role=Role.EVALUATOR, spec=ModelSpec(model=model, api_key_env="X"),
        message="Critique the design you are given.", response_schema=CritiqueOut, config=config,
        config_path=ROOT / "config/pipeline.yaml", workspace=ws, hook_log=tmp_path / "hooks.jsonl",
        provider=provider, resume_dir=tmp_path / "store", records=handle))
    hooks = [json.loads(x) for x in (tmp_path / "hooks.jsonl").read_text().splitlines()]
    return out, hooks


# What a real Evaluator does: views the file it judges by the workspace's own
# path, reads its run's state, tries another run's; then answers (no file).
STEPS = [("file_editor", {"command": "view", "path": "{ws}/study.py"}),
         ("run_records", {"command": "read", "ref": "rec:state/v000001.json"}),
         ("run_records", {"command": "read", "ref": "rec:run-other/state/v000001.json"})]


# Returns STEPS[i] with "{ws}" in its arguments replaced by the workspace path.
def _step(i, ws):
    name, args = STEPS[i]
    return name, {k: v.format(ws=ws) for k, v in args.items()}


# Checks the tool results of the three STEPS: the view shows the candidate, the own
# run's state is served, the other run's is not, no run_records call was denied,
# and the answer accepts.
def _check(results, hooks, out):
    assert len(results) >= len(STEPS), results
    view, own, other = results[:3]
    assert "CANDIDATE-VERSION" in view and "BASE-VERSION" not in view, view
    assert "OWN-RUN-STATE" in own and "not available" not in own, own
    assert "OTHER-RUN" not in other, other
    denied = [h for h in hooks if "run_records" in str(h.get("tool_name")) and h.get("decision") != "allow"]
    assert not denied, denied
    assert out is not None and out.verdict == "accept"


# Provides, per test, a signed-in Claude Code stand-in world with its own state and
# home folders; afterwards stops any sign-in attempt and closes the world.
@pytest.fixture
def claude_world(tmp_path, monkeypatch):
    from harness.subscription import claude_signin
    from tests.support.claude_fixture import sign_in
    from tests.support.claude_standin import ClaudeWorld

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    sign_in(w)
    assert claude_signin.account()["state"] == "connected"
    yield w
    claude_signin.cancel()
    w.close()


# Returns the text of every tool_result block in an Anthropic messages request.
def _tool_results(body):
    out = []
    for m in body.get("messages") or []:
        for c in m.get("content") or [] if isinstance(m.get("content"), list) else []:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                content = c.get("content")
                out.append(" ".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
                           if isinstance(content, list) else str(content or ""))
    return out


# Checks the Evaluator on the pinned Claude Code: it reads the candidate in its
# workspace and its own run's records, and is refused another run's. Needs Claude
# Code.
@needs_claude_code()
def test_the_evaluator_on_claude_code_reads_the_candidate_and_its_runs_records(claude_world, tmp_path):
    from tests.support.claude_standin import answer_schema, minimal

    config, ws, handle = _world(tmp_path)
    seen = {}

    # Stand-in model turn: asks for the next STEPS tool call, then answers with the
    # structured critique.
    def reply(body, n):
        done = _tool_results(body)
        if len(done) < len(STEPS):
            name, args = _step(len(done), ws)
            return {"tool": f"mcp__haskap__{name}", "input": args}
        seen["results"] = done
        return {"structured": minimal(answer_schema(body), value={"verdict": "accept", "issues": []})}

    claude_world.reply = reply
    out, hooks = _ask(tmp_path, config, ws, handle, "claude-code")
    _check(seen.get("results") or [], hooks, out)


# Checks the same on the pinned Codex with a signed-in plan stand-in and no API
# keys. Needs Codex.
@needs_codex()
def test_the_evaluator_on_codex_reads_the_candidate_and_its_runs_records(tmp_path, monkeypatch):
    from tests.support.claude_fixture import toolchains_root
    from tests.support.plan_standin import PlanWorld, fill
    from tests.support.standin_responses import call, text

    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    world = PlanWorld(tmp_path / "switches")
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    world.sign_in()
    config, ws, handle = _world(tmp_path)
    seen = {}

    # Stand-in Responses turn: asks for the next STEPS tool call, then answers with the
    # critique filled to the request's schema.
    def script(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        done = [json.dumps(it.get("output")) for it in body.get("input") or []
                if it.get("type") == "function_call_output"]
        if len(done) < len(STEPS):
            name, args = _step(len(done), ws)
            return call(name, args, namespace="mcp__haskap")
        seen["results"] = done
        return text(json.dumps(fill({"verdict": "accept", "issues": []}, schema)))

    world.api.script = script
    try:
        out, hooks = _ask(tmp_path, config, ws, handle, "openai")
    finally:
        world.close()
    _check(seen.get("results") or [], hooks, out)
