# tests/journeys/test_prelive_stream_faults.py
# Purpose: Pre-live checks of malformed and interrupted model answers on every route.
# Used by: pytest (scripts/run_tests.py collects it); tests/support/prelive.py indexes
#   its tests for make test-prelive.
#
# The faults: a stream whose data: lines are not JSON, an event of a type no
# protocol documents, a stream that ends where its answer should, a connection
# dropped half way, an answer without the usage it was asked for, a truncated
# JSON body, a response.failed event. Whatever arrives, a broken answer is never
# taken as a complete one (the role's answer is a later sound one, or the role
# fails, retries within its bound or pauses, as its route's rule says); what a
# broken request cost stays counted (its calculated cost when usage arrived,
# else its reservation, never $0); a tool call made before the break ran once
# and its work stays; and nothing reaches a route other than the role's. OpenAI's
# streams (Chat Completions and Responses) are checked at the egress proxy against
# HTTP stand-ins (tests/support/stream_standin.py, standin_responses.py). Plan routes
# (claude-code, chatgpt) use the real pinned Claude Code and Codex through
# plan_role with Haskap's own tool server, against
# tests/support/claude_standin.py and standin_responses.py. Each stand-in's fault
# modes are off unless a test names one.

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from tests.support import provider_standin, stream_standin
from tests.support.claude_fixture import needs_claude
from tests.support.plan_standin import needs_codex
from tests.support.policy_lift import (
    lift_claude_relay,  # noqa: F401 - signs Claude Code in
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"


# ================================================================== OpenAI, at the proxy

# Sends one streamed OpenAI request through the egress proxy to upstream, with the call
# admitted on a fresh ledger.
# Returns: (the proxy's row for it, the ledger).
def _through_proxy(tmp_path, upstream: str, path: str, body: dict, monkeypatch):
    from harness.record import prices
    from harness.record.budget import Ledger
    from harness.runtime import proxy as proxy_mod

    led = Ledger(run_usd_ceiling=5.0, stage_usd_ceilings={},
                 envelope_usd=5.0)
    led.prices = prices.snapshot_for(["openai/gpt-5.6-terra"])
    led.admit(call_id="call-1", stage="spec", role="spec", model="openai/gpt-5.6-terra")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", upstream)
    p = proxy_mod.Proxy({"OPENAI_API_KEY": "sk-k"}, log_path=tmp_path / "proxy.jsonl",
                        run_id="run-o", ledger=led).start()
    try:
        token, _ = p.state.mint(role="spec", call_id="call-1", adapter="openai")
        req = urllib.request.Request(p.base_url + path, data=json.dumps(body).encode(),
                                     method="POST", headers={
                                         "Content-Type": "application/json",
                                         "Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
    finally:
        p.stop()
    [row] = [json.loads(x) for x in (tmp_path / "proxy.jsonl").read_text().splitlines()]
    return row, led


# Asserts that the request is outstanding at its calculated cost when its usage arrived,
# else at its reservation, with nothing in flight.
def _charged_as(row: dict, led, usage_arrives: bool) -> None:
    if usage_arrives:
        assert row["usage_unknown"] is False and row["calculated_usd"] > 0
        assert led.outstanding["call-1"] == pytest.approx(row["calculated_usd"], abs=1e-6)
    else:
        assert row["usage_unknown"] is True and row["calculated_usd"] is None
        assert row["reserved_usd"] > 0
        assert led.outstanding["call-1"] == pytest.approx(row["reserved_usd"], abs=1e-6)
    assert led.inflight == {}


# At the proxy, a broken OpenAI Chat Completions stream (which asks for usage) is
# charged its usage when a garbled or undocumented event comes before it, else its
# reservation.
@pytest.mark.parametrize("fault, usage_arrives", [
    ("garbage", True), ("unknown_extra", True), ("cut", False), ("unknown_end", False),
    ("cut_last", False), ("no_usage", False)])
def test_an_openai_chat_stream_that_is_broken_is_charged_its_usage_or_its_reservation(
        fault, usage_arrives, tmp_path, monkeypatch):
    srv = stream_standin.start()
    srv.faults = [fault]
    try:
        row, led = _through_proxy(tmp_path, srv.base + "/v1", "/chat/completions", {
            "model": "gpt-5.6-terra", "stream": True, "max_completion_tokens": 4000,
            "messages": [{"role": "user", "content": "Which file paginates?"}]}, monkeypatch)
    finally:
        srv.shutdown()
        srv.server_close()
    assert srv.faulted == [fault] and len(srv.seen) == 1
    assert srv.seen[0]["body"]["stream_options"] == {"include_usage": True}
    _charged_as(row, led, usage_arrives)


# At the proxy, a broken OpenAI Responses stream, which reports usage only in its
# terminal event, is charged its reservation when that event never arrives with usage.
@pytest.mark.parametrize("reply, usage_arrives", [
    ({"fault": "garbage"}, True), ({"fault": "cut"}, False), ({"fault": "no_usage"}, False),
    ({"fail": {"code": "server_error", "message": "stand-in failure"}}, False)],
    ids=["garbage", "cut", "no_usage", "response.failed"])
def test_an_openai_responses_stream_that_is_broken_is_charged_its_usage_or_its_reservation(
        reply, usage_arrives, tmp_path, monkeypatch):
    from tests.support.standin_responses import Responses

    srv = Responses(lambda body, n: {"text": "ok", **reply})
    try:
        row, led = _through_proxy(tmp_path, srv.base_url, "/responses", {
            "model": "gpt-5.6-terra", "stream": True, "max_output_tokens": 4000,
            "input": "Which file paginates?"}, monkeypatch)
    finally:
        srv.close()
    assert len(srv.responses()) == 1
    _charged_as(row, led, usage_arrives)


# ================================================================== plan routes

# Function-scoped fixture: one stand-in as the upstream of every API route.
# Errors: AssertionError at teardown when any API request reached it.
@pytest.fixture
def paid(monkeypatch):
    from harness.runtime import proxy as proxy_mod

    srv = provider_standin.start()
    for route in ("anthropic", "openai", "kimi", "glm"):
        monkeypatch.setitem(proxy_mod.UPSTREAM, route, srv.base)
    yield srv
    srv.shutdown()
    srv.server_close()
    assert srv.posts == [] and srv.seen == [], "an API route was used"


# Returns: How many times the path guard allowed a command containing marker.
def _ran(hooks: Path, marker: str) -> int:
    rows = [json.loads(x) for x in hooks.read_text().splitlines()] if hooks.exists() else []
    return sum(1 for r in rows if marker in str(r.get("attempted")) and r["decision"] == "allow")


# Returns: Every plan.json record under store.
def _records(store: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in store.rglob("plan.json")]


# ------------------------------------------------------------------ Claude Code (claude-code)

BUILD = "echo built >> out.txt"


# Function-scoped fixture: the pinned Claude Code signed in to the stand-in Anthropic,
# with a short plan backoff; the sign-in is cancelled and the world closed afterwards.
@pytest.fixture
def claude(tmp_path, monkeypatch, paid):
    from harness.subscription import classify, claude_signin
    from tests.support.claude_standin import ClaudeWorld

    w = ClaudeWorld(tmp_path / "world")
    for k, v in w.env().items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    view = claude_signin.start()
    assert view.get("url"), view
    claude_signin.submit(w.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected"
    yield w
    claude_signin.cancel()
    w.close()


# Scripts the builder on Claude Code: one shell command, then its answer, the first
# times answers broken with fault and later ones sound.
def _claude_script(world, *, fault: str, times: int) -> None:
    from tests.support.claude_standin import acted, answer_schema, minimal

    left = {"n": times}

    # Returns: The terminal tool call before the builder has acted, then the BROKEN or
    #   GOOD structured answer.
    def reply(body, n):
        schema = answer_schema(body)
        if not acted(body):
            return {"tool": "mcp__haskap__terminal", "input": {"command": BUILD}}
        what, step = "GOOD", {}
        if left["n"] > 0:
            left["n"] -= 1
            what, step = "BROKEN", {"fault": fault}
        return {"structured": minimal(schema, value={
            "implemented": True, "what_changed": what, "test_added": "none"}), **step}

    world.reply = reply


# Runs a builder on the claude-code plan path.
# Returns: The result of plan_role.run_role_on_plan (the answer and the conversation
#   record).
def _on_claude(tmp_path):
    from harness.agents import schemas
    from harness.config import ModelSpec, load_config
    from harness.models import Role
    from harness.subscription import plan_role

    config = load_config(CONFIG).model_copy(update={"runs_root": tmp_path / "runs",
                                                    "repo_path": tmp_path})
    (tmp_path / "ws").mkdir(exist_ok=True)
    from tests.support.call_scope import call_scope

    # In its call's scope, as sdk_stages makes every call.
    with call_scope(tmp_path / "call-run", "builder"):
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, message="Build it.", response_schema=schemas.BuilderOut,
            spec=ModelSpec(model="anthropic/claude-sonnet-5", api_key_env="ANTHROPIC_API_KEY"),
            config=config, config_path=CONFIG, workspace=tmp_path / "ws",
            hook_log=tmp_path / "hooks.jsonl", provider="claude-code",
            resume_dir=tmp_path / "store"))


# Asserts that Claude Code reached only Anthropic's hosts and authenticated every model
# request with the subscription's bearer token, no key.
def _claude_stays_on_its_subscription(world) -> None:
    hosts = {r["host"] for r in world.requests}
    assert hosts <= {"api.anthropic.com", "claude.com", "platform.claude.com"}, hosts
    assert world.messages and all(m["auth"] == "bearer" and not m["key"]
                                  for m in world.messages), "the subscription paid, no key"


# On Claude Code, one broken answer (cut, cut after content, non-JSON event or truncated
# JSON) is asked again within the bound; the sound answer is recorded and the command
# ran once.
@pytest.mark.toolchain
@needs_claude()
@pytest.mark.parametrize("fault", ["cut", "cut_last", "garbage", "bad_json"])
def test_claude_code_a_broken_answer_is_never_the_role_s_and_the_command_before_it_ran_once(
        fault, claude, tmp_path):
    _claude_script(claude, fault=fault, times=1)
    result, conv = _on_claude(tmp_path)
    assert result.implemented and result.what_changed == "GOOD"
    assert (tmp_path / "ws" / "out.txt").read_text() == "built\n", "the command ran once"
    assert _ran(tmp_path / "hooks.jsonl", BUILD) == 1
    [rec] = _records(tmp_path / "store")
    assert rec["status"] == "completed" and rec["answer"]["what_changed"] == "GOOD"
    assert "BROKEN" not in json.dumps(rec)
    assert 3 <= len(claude.messages) <= 6, "asked again within the bound"
    assert conv.usage["requests"] >= 2
    _claude_stays_on_its_subscription(claude)


# On Claude Code, answers that are always broken pause the role as a connection problem
# after Haskap's bounded retry, with the command's work kept, no answer and no API route
# used.
@pytest.mark.toolchain
@needs_claude()
@pytest.mark.parametrize("fault", ["cut_last", "garbage", "bad_json"])
def test_claude_code_an_answer_that_keeps_arriving_broken_pauses_the_role_with_its_work_saved(
        fault, claude, tmp_path):
    from harness.subscription import classify, plan_role

    _claude_script(claude, fault=fault, times=100)
    with pytest.raises(plan_role.PlanPaused) as stop:
        _on_claude(tmp_path)
    assert stop.value.failure.kind in classify.PAUSES
    assert (tmp_path / "ws" / "out.txt").read_text() == "built\n"
    assert _ran(tmp_path / "hooks.jsonl", BUILD) == 1, "the command was not run again"
    [rec] = _records(tmp_path / "store")
    assert rec["status"] == "paused" and rec.get("answer") is None
    assert rec["thread_id"] == stop.value.thread_id
    assert len(claude.messages) <= 12, "bounded"
    _claude_stays_on_its_subscription(claude)


# Every Claude Code Haskap starts gets CLAUDE_CODE_MAX_RETRIES and no non-streamed
# fallback, so a stream cut every time fails within that bound well before the turn's
# time limit, with the tool call made once and no process left.
@pytest.mark.toolchain
@needs_claude()
def test_claude_code_a_stream_cut_mid_answer_every_time_gives_up_within_its_retry_bound(
        claude, tmp_path, monkeypatch):
    import subprocess as sp

    from harness.subscription import claude_code as cc
    from harness.subscription import claude_runtime as cr
    from tests.support import procs, testroot
    from tests.support.claude_mcp import Mcp

    started: list[dict] = []
    turn = {"on": False}
    real_popen = sp.Popen

    # Records the environment of each process started during the turn, then starts it.
    def popen(argv, *a, **kw):
        if turn["on"]:
            started.append(dict(kw.get("env") or {}))
        return real_popen(argv, *a, **kw)

    monkeypatch.setattr(cr.subprocess, "Popen", popen)
    sock = testroot.tools_socket("cut")
    mcp = Mcp(sock)
    claude.queue({"tool": "mcp__haskap__terminal", "input": {"command": "make build"}})
    claude.reply = lambda body, n: ({"structured": {"ok": "BROKEN"}, "fault": "cut"}
                                    if body.get("stream") else {"status": 500})
    limit = 120
    try:
        rt = cr.ClaudeRuntime(instructions="R", tools_socket=sock)
        rt.start()
        sid = rt.start_thread(model="claude-sonnet-5", instructions="R")["id"]
        began, turn["on"] = time.monotonic(), True
        out = rt.run_turn(sid, [{"type": "text", "text": "Build it."}], output_schema={
            "type": "object", "properties": {"ok": {"type": "string"}}, "required": ["ok"]},
            timeout=limit)
        turn["on"] = False
        took = time.monotonic() - began
    finally:
        mcp.close()
    assert started and all(e.get("CLAUDE_CODE_MAX_RETRIES") == cr.MAX_RETRIES
                           and e.get("CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK") == "1"
                           for e in started)
    bound = 1 + int(cr.MAX_RETRIES)
    assert out.status == "failed" and out.error["code"] != "haskapTimeout"
    assert "BROKEN" not in out.text
    assert len(mcp.calls) == 1, "the tool call was not repeated"
    after_tool = [m["body"].get("stream") is True for m in claude.messages[1:]]
    streamed, whole = after_tool.count(True), after_tool.count(False)
    assert 2 <= streamed <= bound, "the cut stream was asked again, within the bound"
    assert whole == 0, "no non-streamed re-send of the broken request"
    assert took < limit / 4, "given up on, not ended by the turn's time limit"
    assert rt.proc is None
    binary, home = str(cc.installed()["binary"]), str(cc.config_dir())

    # Returns: True when pid's environment names this test's Claude Code home.
    def of_this_test(pid: int) -> bool:
        try:
            return home in Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
        except OSError:
            return False

    assert [p for p, argv in procs.commands().items()
            if binary in " ".join(argv) and of_this_test(p)] == [], "a Claude Code is left"


# On Claude Code a whole answer without usage is taken once, its request counted on the
# plan without invented tokens.
@pytest.mark.toolchain
@needs_claude()
def test_claude_code_an_answer_without_usage_is_taken_once_and_its_request_counted(
        claude, tmp_path):
    _claude_script(claude, fault="no_usage", times=1)
    result, conv = _on_claude(tmp_path)
    assert result.what_changed == "BROKEN", "the whole answer, with no usage, is the answer"
    assert len(claude.messages) == 2, "not asked again"
    assert _ran(tmp_path / "hooks.jsonl", BUILD) == 1
    assert conv.usage["requests"] == 2
    assert conv.usage["input"] == 900, "only the first request reported its tokens"
    _claude_stays_on_its_subscription(claude)


# ------------------------------------------------------------------ Codex (chatgpt)

NS = "mcp__haskap"
MAKE = "echo built >> built.txt && echo done"


# Function-scoped fixture: the pinned Codex signed in to the stand-in ChatGPT account,
# its Responses API answering with codex["script"], and a git worktree to work in.
# Returns: The state dict (api, repo, wt, runs, tmp, script); the stand-ins are closed
#   afterwards.
@pytest.fixture
def codex(tmp_path, monkeypatch, paid):
    from harness.subscription import classify, openai_signin
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses

    auth = OpenAIAuth()
    state: dict = {}
    api = Responses(lambda body, n: state["script"](body, n))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "harness/r/abc1234567",
                    str(wt)], check=True)
    state.update(api=api, repo=repo, wt=wt, runs=tmp_path / "runs", tmp=tmp_path)
    yield state
    api.close()
    auth.close()


# Scripts the builder on Codex: one shell command, then broken for the first times
# answers and a sound one after.
def _codex_script(codex, broken: dict, *, times: int) -> None:
    from tests.support.standin_responses import call, text

    left = {"n": times}

    # Returns: The terminal call before any output, then broken, then the GOOD answer.
    def script(body, n):
        if not any(it.get("type") == "function_call_output" for it in body.get("input") or []):
            return call("terminal", {"command": MAKE}, namespace=NS)
        if left["n"] > 0:
            left["n"] -= 1
            return broken
        return text('{"answer": "GOOD", "note": null}')

    codex["script"] = script


# Runs a builder on the chatgpt plan path with a small answer schema.
# Returns: The result of plan_role.run_role_on_plan (the answer and the conversation
#   record).
def _on_codex(codex, config):
    from pydantic import BaseModel

    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription import plan_role

    # The builder's answer schema for these tests.
    class Out(BaseModel):
        answer: str
        note: str = ""

    cfg = config.model_copy(update={"repo_path": codex["repo"], "runs_root": codex["runs"]})
    from tests.support.call_scope import call_scope

    # In its call's scope, as sdk_stages makes every call.
    with call_scope(codex["tmp"] / "call-run", "builder"):
        return asyncio.run(plan_role.run_role_on_plan(
            role=Role.BUILDER, message="build it", response_schema=Out, config=cfg,
            spec=ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY"),
            config_path=CONFIG, workspace=codex["wt"], hook_log=codex["tmp"] / "hooks.jsonl",
            resume_dir=codex["tmp"] / "store"))


# Returns: The Responses stand-in reply for a fault kind: a response.failed event, or
#   the BROKEN answer with the fault.
def _broken(kind: str) -> dict:
    if kind == "response.failed":
        return {"fail": {"code": "server_error", "message": "stand-in failure"}}
    return {"text": '{"answer": "BROKEN", "note": null}', "fault": kind}


# On Codex, one broken response (dropped mid-stream, response.failed, or a non-JSON
# answer item) is continued once by Haskap; the sound answer is recorded and the command
# ran once.
@pytest.mark.toolchain
@needs_codex()
@pytest.mark.parametrize("kind", ["cut", "response.failed", "garbage"])
def test_codex_a_broken_response_is_never_the_role_s_and_the_command_before_it_ran_once(
        kind, codex, config):
    _codex_script(codex, _broken(kind), times=1)
    result, conv = _on_codex(codex, config)
    assert result.answer == "GOOD"
    assert (codex["wt"] / "built.txt").read_text() == "built\n", "the command ran once"
    assert _ran(codex["tmp"] / "hooks.jsonl", MAKE) == 1
    [rec] = _records(codex["tmp"] / "store")
    assert rec["status"] == "completed" and rec["answer"]["answer"] == "GOOD"
    assert len(codex["api"].responses()) == 3
    assert conv.thread_id and conv.billing == "plan"


# On Codex, responses that always drop or fail pause the role as ambiguous after one
# retry, with the work and its thread kept and no answer.
@pytest.mark.toolchain
@needs_codex()
@pytest.mark.parametrize("kind", ["cut", "response.failed"])
def test_codex_a_response_that_keeps_breaking_pauses_the_role_with_its_work_saved(
        kind, codex, config):
    from harness.subscription import classify, plan_role

    _codex_script(codex, _broken(kind), times=100)
    with pytest.raises(plan_role.PlanPaused) as stop:
        _on_codex(codex, config)
    assert stop.value.failure.kind == classify.AMBIGUOUS
    assert (codex["wt"] / "built.txt").read_text() == "built\n"
    assert _ran(codex["tmp"] / "hooks.jsonl", MAKE) == 1, "the command was not run again"
    [rec] = _records(codex["tmp"] / "store")
    assert rec["status"] == "paused" and rec.get("answer") is None
    assert rec["thread_id"] == stop.value.thread_id
    assert len(codex["api"].responses()) == 3, "the first try and one retry"


# On Codex, an answer item garbled every time ends the call with no answer after one
# request for the answer alone; the command ran once and its work stays.
@pytest.mark.toolchain
@needs_codex()
def test_codex_a_response_garbled_every_time_ends_the_role_without_an_answer(codex, config):
    _codex_script(codex, _broken("garbage"), times=100)
    result, _conv = _on_codex(codex, config)
    assert result is None
    [rec] = _records(codex["tmp"] / "store")
    assert rec["status"] == "no_answer" and rec.get("answer") is None
    assert "BROKEN" not in json.dumps(rec)
    assert (codex["wt"] / "built.txt").read_text() == "built\n"
    assert _ran(codex["tmp"] / "hooks.jsonl", MAKE) == 1
    assert len(codex["api"].responses()) == 3, "the task, its answer, one request for the answer"


# On Codex, response.completed without usage is taken once as the answer, and the plan's
# token count holds only the reported usage.
@pytest.mark.toolchain
@needs_codex()
def test_codex_a_response_without_usage_is_taken_once_and_its_tokens_not_invented(
        codex, config):
    _codex_script(codex, {"text": '{"answer": "WHOLE", "note": null}', "fault": "no_usage"},
                  times=1)
    result, conv = _on_codex(codex, config)
    assert result.answer == "WHOLE"
    assert len(codex["api"].responses()) == 2, "not asked again"
    assert _ran(codex["tmp"] / "hooks.jsonl", MAKE) == 1
    assert conv.usage["input"] == 100 and conv.usage["output"] == 20, (
        "only the first response's reported usage")
    [rec] = _records(codex["tmp"] / "store")
    assert rec["status"] == "completed"
