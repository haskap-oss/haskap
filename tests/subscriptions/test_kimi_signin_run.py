# tests/subscriptions/test_kimi_signin_run.py
# Purpose: Checks a run whose builder and research are on Kimi Code through the Kimi
#   sign-in, run through the command a person's Start runs, to the end of its post-run
#   validation.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/execution/test_resume_recovers_lost_research_journey.py imports this module.
# The command is harness run --ticket ... --workflow-json ...: the builder,
# Documentation, research, the dependency check and the escalation on
# kimi-code/kimi-for-coding, the run's supervisor opening their sessions on the Kimi
# Code CLI (the stand-in CLI tests/support/kimi_cli_standin.py and, where installed, the
# pinned CLI itself in the sandbox Haskap gives it), signed in to the stand-in Kimi
# account (tests/support/kimi_world.py), with Haskap's tools served from inside the
# run's sandbox over MCP. The reviewers and the coordinator use Anthropic's API through
# the egress proxy to a local recorder (tests/support/model_recorder.py). No Kimi Code
# key is used anywhere; the only substitutions are the providers and the CLI.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.claude_fixture import toolchains_root
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import KimiWorld, reply_call, reply_text

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
MODEL = "kimi-code/kimi-for-coding"
FIX = ("printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
       " > src/paginate.py && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
       "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
       " >> test_paginate.py && echo fixed")
_SCHEMA = re.compile(r"matches this JSON schema:\n(\{.*\})", re.DOTALL)


# Stand-in Kimi reply, decided from the request alone (the answer schema Haskap put in
# the message and whether a tool result is there): research approaches, or the builder's
# fix command then its answer; anything else gets an HTTP 400.
def _answer(body: dict, n: int) -> dict:
    from tests.support.plan_standin import fill

    texts = "\n".join(
        m["content"] if isinstance(m.get("content"), str) else
        "\n".join(p.get("text", "") for p in m.get("content") or [] if isinstance(p, dict))
        for m in body.get("messages") or [])
    m = _SCHEMA.search(texts)
    schema = json.loads(m.group(1)) if m else {}
    props = set(schema.get("properties") or {})
    acted = any(x.get("role") == "tool" for x in body.get("messages") or [])
    tools = {t["function"]["name"] for t in body.get("tools") or []}
    if "approaches" in props:
        return reply_text(json.dumps(fill({"approaches": [
            {"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t"} for i in (1, 2)]},
            schema)))
    if "implemented" in props:
        if not acted and "mcp__haskap__terminal" in tools:
            return reply_call("mcp__haskap__terminal", {"command": FIX})
        return reply_text(json.dumps(fill({"implemented": True, "what_changed": "ceiling division",
                                           "test_added": "test_a_partial_last_page_counts"},
                                          schema)))
    return {"status": 400, "error": {"error": {"message": f"unscripted: {sorted(props)}"}}}


# Returns every event in the run's audit.jsonl.
def _audit(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns the rows of a JSONL file, or [] when it is missing.
def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Function-scoped fixture, run once with the stand-in CLI and once with the pinned CLI:
# scratch data folders, the stand-in Kimi account signed in, a seeded GitHub clone, a
# ticket and a version 4 workflow definition with the Kimi Code chains.
# Returns: The scratch folders, the harness run argv and env, the Kimi world and the
# recorder (yielded); all are stopped or closed afterwards.
@pytest.fixture(params=["standin", pytest.param("pinned", marks=[pytest.mark.toolchain,
                                                                 needs_real_cli()])])
def kimi_run(tmp_path, monkeypatch, request):
    from harness.config import load_config
    from harness.decide import ticket_doc
    from harness.github.clones import ensure_clone
    from harness.models import Ticket
    from harness.subscription import kimi_server
    from harness.workflow import v4
    from tests.support.github_world import FULL
    from tests.support.kimi_fixture import STANDIN, reset_state, sign_in
    from tests.support.model_recorder import TICKET, WRAPPER, Recorder, Script
    from tests.support.standin import seed_github, write_config

    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_CODE_API_KEY",
                 "HASKAP_PROVIDER_ENDPOINTS"):
        monkeypatch.delenv(name, raising=False)
    # The installed toolchains stay where they are: the data home moves to
    # this test's directory, and the toolchains' root would move with it.

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    world = KimiWorld(script=_answer)
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    if request.param == "standin":
        monkeypatch.setenv(kimi_server.STANDIN_ENV, str(STANDIN))
    else:
        monkeypatch.delenv(kimi_server.STANDIN_ENV, raising=False)
    reset_state()
    recorder = Recorder(Script("pass"))
    try:
        from harness.runtime import provider_keys

        # The reviewers' key, saved as a person saves one: a team is checked
        # against the saved credentials before it starts.
        provider_keys.save("anthropic", "sk-ant-recorder-not-a-key-0000000000")
        sign_in(world)
        kimi_server.stop()        # the run does not need the server, only the sign-in
        _bare, git_base = seed_github(tmp_path)
        clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
        work = tmp_path / "work"
        work.mkdir()
        config_path = write_config(work, modes=True)
        (work / "tickets").mkdir()
        ticket = work / "tickets" / "0001-T-1.md"
        ticket.write_text(ticket_doc.render(Ticket(**TICKET), source="the test; no model call"))
        # Resolved where the run starts, as the page's server does: the
        # shipped specifications a team is bound to are read there.
        monkeypatch.chdir(work)
        cfg = load_config(config_path, mode="trial", repo_path=clone)
        # Each agent's chain: the builder, Documentation (its work is in the
        # candidate), research, the dependency check and the escalation on
        # Kimi Code; the rest on Anthropic's API.
        params = v4.build_parameters(cfg, builders=1)
        for slot, a in params["agents"].items():
            a["chain"] = [{"route": "kimi-code", "model": MODEL}
                          if slot in ("dependency-check", "escalation", "builder-a", "documentation",
                                      "research")
                          else {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}]
        params.update({"run_usd": 3.0, "max_rounds": 2, "allowance_approved": True})
        problems = v4.check_parameters(params, cfg, config_path)
        assert not problems, [(p.path, p.message) for p in problems]
        definition = v4.canonical(params, cfg, config_path)
        script = work / "recorded_harness.py"
        script.write_text(WRAPPER.format(root=str(ROOT)))
        env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
               "HASKAP_TEST_PROVIDER": recorder.url,
               "HASKAP_PLAN_MAX_REQUESTS": "30", "HASKAP_PLAN_RETRIES": "0"}
        assert not any(k.startswith("KIMI") and k.endswith("KEY") for k in env)
        argv = [sys.executable, str(script), "--config", str(config_path), "--mode", "trial",
                "--tickets-root", str(work / "tickets"), "--repo", str(clone),
                "run", "--ticket", str(ticket), "--workflow-json", json.dumps(definition)]
        yield {"tmp": tmp_path, "work": work, "argv": argv, "env": env, "world": world,
               "recorder": recorder}
    finally:
        kimi_server.stop()
        reset_state()
        recorder.close()
        world.close()


# Checks that the run exits 0 with post-run validation passed and that its records show
# the sign-in route, plan calls on kimi-code-signin, no Kimi traffic through the proxy,
# one guarded tool call in the sandbox, and only Haskap's tools offered.
def test_a_run_on_kimi_sign_in_passes_its_post_run_validation_and_exits_0(kimi_run):
    done = subprocess.run(kimi_run["argv"], cwd=kimi_run["work"], env=kimi_run["env"],
                          capture_output=True, text=True, timeout=900, check=False,
                          stdin=subprocess.DEVNULL)
    out = done.stdout + done.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    run = kimi_run["work"] / "runs" / ids[0]
    audit = _audit(run)
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], (failed, out[-3000:])
    assert done.returncode == 0, out[-3000:]
    assert [e["state"] for e in audit if e["event"] == "postrun_result"][-1:] == ["passed"], out[-3000:]
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval"
    # The run decided at its start that Kimi Code goes through the sign-in.
    [routes] = [e for e in audit if e["event"] == "billing_routes"]
    assert routes["kimi_via"] == "signin"
    assert ["builder", MODEL] in routes["plan_roles"] and ["rnd_compare", MODEL] in routes["plan_roles"]
    assert all(m.startswith("kimi-code/") for _, m in routes["plan_roles"])
    plan = {e["role"]: e for e in audit if e["event"] == "plan_call"}
    assert set(plan) == {"builder", "rnd_compare"}
    for e in plan.values():
        assert e["provider"] == "kimi-code-signin" and e["outcome"] == "ok"
        assert e["thread_id"].startswith("session_") and e["requests"] >= 1
    assert plan["builder"]["tool_calls"] == 1 and plan["builder"]["requests"] == 2
    assert not [e for e in audit if e["event"] == "billing_transition"]
    # Nothing on Kimi Code went through the egress proxy or a key; the
    # reviewers' calls did, to Anthropic.
    proxy = _jsonl(run / "proxy.jsonl")
    assert proxy and not [r for r in proxy if "kimi" in json.dumps(r.get("provider") or "")]
    # The builder's one tool call ran in the run's sandbox through Haskap's
    # tool server, with a guard record naming this run, the builder and its
    # conversation.
    spans = _jsonl(run / "spans.jsonl")
    [build] = [s for s in spans if s["role"] == "builder" and not s.get("tool_name")]
    assert build["grant_id"] is None and build["attributes"]["harness.billing"] == "plan"
    assert build["attributes"]["harness.plan.provider"] == "kimi-code-signin"
    calls = [s for s in spans if s.get("parent_span_id") == build["span_id"]
             and s.get("tool_name") not in (None, "message")]
    hooks = [h for h in _jsonl(run / "hooks.jsonl") if h["conversation_id"] == build["conversation_id"]]
    assert [c["tool_name"] for c in calls] == ["terminal"] and len(hooks) == 1
    assert {(h["run_id"], h["role"]) for h in hooks} == {(ids[0], "builder")}
    # What the model was sent: Haskap's tools only, the role's instructions.
    reqs = kimi_run["world"].chat_requests()
    assert reqs
    for r in reqs:
        names = {t["function"]["name"] for t in r["body"].get("tools") or []}
        # A role without tools is offered none; any other only Haskap's.
        assert all(n.startswith("mcp__haskap__") for n in names), names
    builder_tools = {t["function"]["name"] for r in reqs for t in r["body"].get("tools") or []
                     if "implemented" in json.dumps(r["body"]["messages"])}
    assert "mcp__haskap__terminal" in builder_tools
    from harness.decide import integrity

    assert integrity.state(run)["state"] == "passed"
