# tests/entries/test_real_clients_on_plans.py
# Purpose: The pinned Codex and Claude Code themselves, each launched as its own adapter launches
#   it, re-hosted on a plan (harness.entries.rehost): each request the client sends to Haskap's
#   real model proxy is answered by a turn of the plan's own runtime, given the client's own
#   tools over MCP: the GitHub Copilot CLI (the project's stand-in, tests/support/
#   copilot_standin.py, run by Haskap's copilot_runtime in its sandbox) for a Copilot plan, the
#   pinned Claude Code against the stand-in Anthropic (tests/support/claude_standin.py) for the
#   Claude plan. The plan's turn calls the client's shell tool; the call goes back to the client in its own protocol (Codex's Responses API, Claude
#   Code's Messages), the client asks Haskap's safety check (stood in, allowing), runs the
#   command (it writes proof.txt) and sends the result, which answers the waiting call; the same
#   turn ends with the CLI's answer, and the client exits 0. Outside a jail: the model path is
#   under test. Skipped where the pinned client is not installed.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from harness.entries import install, proxy_grant_ttl, registry, rehost, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.runtime import dispatch_gate, proxy
from tests.entries import test_real_clients_translated as _real
from tests.support import strict_providers as sp
from tests.support.glm_coding_fixture import glm  # noqa: F401 - the GLM Coding Plan, stood in

risk = _real.risk          # Haskap's safety check, stood in (allowing)

PROOF_CMD = f"echo {sp.PROOF} > proof.txt"
# Each client's own shell tool and the arguments it takes (Codex: exec_command's cmd; Claude
# Code: Bash's command), as the CLI's scripted turn calls it.
CALLS = {"codex": ("exec_command", {"cmd": PROOF_CMD}),
         "claude-code": ("Bash", {"command": PROOF_CMD, "description": "write the proof"})}


# Each plan an entry is re-hosted on: (connection, provider route, a model on it).
PLANS = {"copilot": ("copilot_sub", "copilot", "copilot/claude-sonnet-4.5"),
         "claude-plan": ("claude_sub", "claude-code", "claude-code/claude-haiku-5-5"),
         "chatgpt-plan": ("chatgpt_sub", "chatgpt", "chatgpt/gpt-6-luna"),
         "kimi-plan": ("kimi_sub", "kimi-code", "kimi-code/kimi-for-coding"),
         "glm-plan": ("glm_sub", "glm-coding", "glm-coding/glm-5.3")}
# Each plan's own client is not re-hosted there (Claude Code on the Claude plan, Codex on the
# ChatGPT plan: its own sign-in, or its requests relayed with the plan's token).
OWN = {("claude-code", "claude-plan"), ("codex", "chatgpt-plan")}
CELLS = [(e, plan) for plan in PLANS for e in sorted(CALLS) if (e, plan) not in OWN]


# The ChatGPT plan, stood in: OpenAI's sign-in (signed in) and a Responses API answering each turn
# of the plan's runtime (the pinned Codex app-server) by ``script`` (tests/support/
# standin_responses.py), as tests/subscriptions/test_subscription_codex.py sets it up.
@pytest.fixture
def chatgpt_plan(tmp_path, monkeypatch):
    import urllib.request

    from harness.subscription import openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses

    auth = OpenAIAuth()
    state = {"replies": []}
    api = Responses(lambda body, n: state["replies"].pop(0) if state["replies"]
                    else {"text": "done"})
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    yield state
    api.close()
    auth.close()


@pytest.mark.parametrize("entry_id,plan_id", CELLS)
def test_the_real_client_runs_rehosted_on_a_plan(request, tmp_path, monkeypatch, risk, entry_id,
                                                 plan_id):
    if not _real._installed(entry_id):
        pytest.skip(f"the pinned {entry_id} is not installed here, or does not run here")
    tool, args = CALLS[entry_id]
    connection, route, model = PLANS[plan_id]
    script = ""
    if plan_id == "copilot":
        request.getfixturevalue("copilot").sign_in()
        # The stand-in CLI's script: call the client's shell tool, then answer.
        script = f"CALL {tool} {json.dumps(args)}\n"
    elif plan_id == "kimi-plan":
        from tests.support.kimi_world import reply_call, reply_text

        kimi = request.getfixturevalue("kimi")
        kimi.real()          # the pinned Kimi Code CLI itself, against the stand-in account
        kimi.sign_in()
        # The stand-in Kimi API's answers to the plan's CLI: the client's tool (by its name on
        # Haskap's MCP server), once offered and not yet run, then an answer.
        def kimi_script(body, n):
            names = [t["function"]["name"] for t in body.get("tools") or []]
            ran = any(m.get("role") == "tool" for m in body.get("messages") or [])
            if not ran and "mcp__haskap__" + tool in names:
                return reply_call("mcp__haskap__" + tool, args)
            return reply_text("done")

        kimi.world.script = kimi_script
    elif plan_id == "glm-plan":
        from harness.subscription import claude_runtime

        # The pinned Claude Code on the GLM Coding Plan's profile against the stand-in Z.ai
        # (tests/support/glm_coding_fixture.py): the client's tool, then an answer.
        request.getfixturevalue("glm").world.steps.extend(
            [{"tool": claude_runtime.TOOL_PREFIX + tool, "input": args}, {"text": "done"}])
    elif plan_id == "chatgpt-plan":
        from tests.support.standin_responses import call, text

        # The stand-in Responses API's answers to the plan's Codex: the client's tool (Codex
        # offers MCP tools in the namespace mcp__<server>), then an answer.
        request.getfixturevalue("chatgpt_plan")["replies"].extend(
            [call(tool, args, namespace="mcp__haskap"), text("done")])
    else:
        from harness.subscription import claude_runtime

        claude = request.getfixturevalue("claude")
        claude.sign_in()
        # The stand-in Anthropic's answers to the plan's Claude Code: the client's tool (by its
        # name on Haskap's MCP server), then an answer.
        claude.world.queue({"tool": claude_runtime.TOOL_PREFIX + tool, "input": args},
                           {"text": "done"})
    monkeypatch.setattr(dispatch_gate, "decide", lambda route, **kw: SimpleNamespace(
        ok=True, billing="subscription", state="on", reason="", code=""))
    entry = registry.entries()[entry_id]
    assert entry.manifest.models.connections[connection] == "rehost"
    assert not support.adapter_refusal(entry.manifest, connection, "local")
    told: list[str] = []
    conversation = rehost.Conversation
    monkeypatch.setattr(rehost, "Conversation", lambda *a, **kw: told.append(
        kw["workspace"]) or conversation(*a, **kw))
    with proxy.Proxy({}, generations={}) as p:
        token, gid = entry_run._model_grant(entry.manifest, p.state, entry.id, route,
                                            connection, "call-plan")
        beat = threading.Event()

        def renew():       # the run's heartbeat (harness.entries.run)
            while not beat.wait(5):
                p.state.extend(gid, proxy_grant_ttl())

        threading.Thread(target=renew, daemon=True).start()
        for d in ("ws", "outputs", "scratch"):
            (tmp_path / d).mkdir()
        # As an orchestrator's grant is noted, whose own folder is not its agent's.
        assert p.state.set_workdir(gid, str(tmp_path / "scratch"), (str(tmp_path / "ws"),))
        task = tmp_path / "task.md"
        task.write_text("Write the proof file.\n" + script, encoding="utf-8")
        ctx = RunContext(entry=entry, entry_point=entry.manifest.entry_points[0],
                         install_dir=install.installed(entry), workspace=tmp_path / "ws",
                         outputs_dir=tmp_path / "outputs", scratch=tmp_path / "scratch",
                         inputs={"task": task}, connection=connection, model=model,
                         proxy_port=int(p.base_url.rsplit(":", 1)[1]), proxy_token=token,
                         risk_socket=risk.path)
        plan = entry_run.load_runner(entry).prepare(ctx)
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "scratch"), **plan.env}
        env.setdefault("HASKAP_RISK_SOCKET", risk.path)
        argv, env = _real.launch_here(list(plan.argv), env, tmp_path / "scratch")
        try:
            r = subprocess.run(argv, env=env, cwd=plan.chdir, capture_output=True,
                               text=True, timeout=240, stdin=subprocess.DEVNULL, check=False)
        finally:
            beat.set()
            for convs in list(p.state.rehosted.values()):
                for conv in list(convs.values()):
                    conv.close(wait=5)
        calls = list(p.state.calls)
    said = f"{entry_id} on {plan_id}: exit {r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-2000:]}"
    assert r.returncode == 0, said
    assert risk.asked == [PROOF_CMD], (risk.asked, said)
    assert _real.written(tmp_path / "ws" / "proof.txt").strip() == sp.PROOF, said
    assert calls and all(c.status == 200 and c.billing == "subscription" for c in calls), calls
    assert all(c.provider == route for c in calls), calls
    # The plan's client is told the folder this client itself says it works in.
    assert told and set(told) <= {str(tmp_path / "ws"), str(tmp_path / "scratch")}
    assert str(tmp_path / "ws") in told, told
