# tests/subscriptions/test_claude_run.py
# Purpose: Checks runs on the Claude subscription, through the command a run uses, to
#   the end of their post-run validation, including a limit continued on a paid backup
#   and a record whose Claude evidence was removed.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/subscriptions/test_claude_stopped_builder_resume.py imports run_setup, FIRST
#   and helpers.
# The command is harness run --ticket ... --workflow-json ... with the builder on Claude
# Sonnet 5, Documentation on Anthropic's API and the other agents on GPT. The builder
# runs on the Claude subscription: the run's supervisor starts the pinned Claude Code,
# unmodified, in its own sandbox, with the Claude sign-in it holds, and its tools are
# Haskap's, served from inside the run's sandbox over the MCP bridge. Research and the
# reviewers use OpenAI's API through the egress proxy. The providers are local
# stand-ins: Anthropic
# (tests/support/claude_standin.py, which the real Claude Code signs in to and calls)
# and a recorder for the API (tests/support/model_recorder.py). Nothing here reaches
# Anthropic or OpenAI, and nothing here says anything about their services.

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support.claude_fixture import toolchains_root
from tests.support.claude_standin import (
    acted,
    answer_schema,
    minimal,
    needs_claude_code,
)

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.toolchain, pytest.mark.slow, needs_claude_code(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
LIMIT = {"status": 429, "headers": {"anthropic-ratelimit-unified-status": "rejected",
                                    "anthropic-ratelimit-unified-representative-claim": "five_hour"},
         "body": {"type": "error", "error": {"type": "rate_limit_error", "message": "limit"}}}


# Returns every event in the run's audit.jsonl.
def _audit(run: Path) -> list[dict]:
    return [json.loads(x) for x in (run / "audit.jsonl").read_text().splitlines()]


# Returns the rows of a JSONL file, or [] when it is missing.
def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Stand-in Claude replies for the builder: the fix with a probe of whether Claude Code's
# sign-in can be read from where its tools run, then its report. With limit_after_tool
# set, the request after the tool call gets a confirmed usage limit (HTTP 429).
class Answers:
    # Keeps the probe command; the limit is off.
    def __init__(self, probe: str):
        self.probe, self.limit_after_tool = probe, False

    # Answers one request: a minimal answer for non-builder schemas, the fix and probe,
    # the limit, or the builder's report.
    def __call__(self, body: dict, n: int):
        from tests.support.model_recorder import FIX

        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            return {"tool": "mcp__haskap__terminal", "input": {"command": FIX + " && " + self.probe}}
        if self.limit_after_tool:
            return LIMIT
        return {"structured": minimal(schema, value={
            "implemented": True, "what_changed": "ceiling division",
            "test_added": "test_a_partial_last_page_counts"})}


# Context manager that prepares a whole run: scratch data folders, a stand-in Anthropic
# signed in through Claude Code, the API recorder, a seeded GitHub clone, a ticket and
# the harness wrapper.
# Returns: A dict with the folders, an argv(builder) function, the env, the world,
# answers, recorder, account org and Claude Code home (yielded); the recorder and world
# are closed afterwards.
@contextlib.contextmanager
def _setup(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.decide import ticket_doc
    from harness.github.clones import ensure_clone
    from harness.models import Ticket
    from harness.subscription import claude_code, claude_signin
    from harness.workflow import v4
    from tests.support.claude_standin import ClaudeWorld
    from tests.support.github_world import FULL
    from tests.support.model_recorder import TICKET, WRAPPER, Recorder, Script
    from tests.support.standin import seed_github, write_config

    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "HASKAP_LOCAL_ONLY",
                 "HASKAP_PROVIDER_ENDPOINTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    probe = (f"(cat {tmp_path}/claude-code/config/.credentials.json; ls {tmp_path}/claude-code;"
             " env) 2>&1 | head -c 4000")
    answers = Answers(probe)
    world = ClaudeWorld(tmp_path / "claude-world", answer=answers)
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    view = claude_signin.start()
    claude_signin.submit(world.approve(view["url"]))
    assert claude_signin.account()["state"] == "connected"
    recorder = Recorder(Script("pass"))
    _bare, git_base = seed_github(tmp_path)
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    work = tmp_path / "work"
    work.mkdir()
    config_path = write_config(work, modes=True)
    (work / "tickets").mkdir()
    ticket = work / "tickets" / "0001-T-1.md"
    ticket.write_text(ticket_doc.render(Ticket(**TICKET), source="the test; no model call"))
    cfg = load_config(config_path, mode="trial", repo_path=clone)
    script = work / "recorded_harness.py"
    script.write_text(WRAPPER.format(root=str(ROOT)))

    # Returns the run's command with the builder on the given chain, Documentation on
    # Anthropic's API and every other agent on OpenAI's API.
    # Errors: AssertionError when the workflow parameters do not check.
    def argv(builder: list[dict]) -> list[str]:
        with contextlib.chdir(work):
            params = v4.build_parameters(cfg, builders=1)
            for a in params["agents"].values():
                a["chain"] = [{"route": "openai", "model": "openai/gpt-5.6-terra"}]
            params["agents"]["builder-a"]["chain"] = list(builder)
            # Documentation builds the change too: on the builder's family
            # (Anthropic's API, the recorder), so the reviewers stay independent.
            params["agents"]["documentation"]["chain"] = [
                {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}]
            params.update({"run_usd": 3.0, "max_rounds": 2, "allowance_approved": True})
            problems = v4.check_parameters(params, cfg, config_path)
            assert not problems, [(p.path, p.message) for p in problems]
            definition = v4.canonical(params, cfg, config_path)
        return [sys.executable, str(script), "--config", str(config_path), "--mode", "trial",
                "--tickets-root", str(work / "tickets"), "--repo", str(clone),
                "run", "--ticket", str(ticket), "--workflow-json", json.dumps(definition)]

    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           # The API key the reviewers' calls carry, to the recorder: never
           # Claude Code's.
           "ANTHROPIC_API_KEY": "sk-recorder-anthropic", "OPENAI_API_KEY": "sk-recorder-openai",
           "HASKAP_TEST_PROVIDER": recorder.url, "HASKAP_PLAN_MAX_REQUESTS": "30",
           "HASKAP_PLAN_RETRIES": "0"}
    try:
        yield {"tmp": tmp_path, "work": work, "argv": argv, "env": env, "world": world,
               "answers": answers, "recorder": recorder,
               "org": claude_signin.account()["org"], "home": claude_code.home()}
    finally:
        recorder.close()
        world.close()


# Function-scoped fixture: the _setup dict for one test.
@pytest.fixture
def run_setup(tmp_path, monkeypatch):
    with _setup(tmp_path, monkeypatch) as s:
        yield s


# Runs the harness with the builder on builder and returns its output, exit code and run
# folder.
# Errors: AssertionError when the output has no run id.
def _run(s, builder) -> tuple[str, int, Path]:
    done = subprocess.run(s["argv"](builder), cwd=s["work"], env=s["env"], capture_output=True,
                          text=True, timeout=900, check=False, stdin=subprocess.DEVNULL)
    out = done.stdout + done.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    return out, done.returncode, s["work"] / "runs" / ids[0]


# The builder's chain: Claude Sonnet 5 on the Claude subscription, nothing behind it.
FIRST = [{"route": "claude-code", "model": "anthropic/claude-sonnet-5"}]


# Module-scoped fixture: one run with the builder on FIRST, its world closed and the
# environment restored once done.
# Returns: The run's output, exit code, folder, account org and the messages the
# stand-in Claude received.
@pytest.fixture(scope="module")
def first(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp, _setup(tmp_path_factory.mktemp("first"), mp) as s:
        out, code, run = _run(s, FIRST)
        return {"out": out, "code": code, "run": run, "org": s["org"],
                "messages": list(s["world"].messages)}


# Checks that the run passes post-run validation and integrity, that its records show
# the builder on Claude Code with the sign-in and no switch, and that the builder's
# tools could not read Claude Code's sign-in or any API key.
def test_a_run_on_the_claude_subscription_passes_its_post_run_validation(first):
    out, code, run = first["out"], first["code"], first["run"]
    audit = _audit(run)
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], (failed, out[-3000:])
    assert code == 0, out[-3000:]
    assert [e["state"] for e in audit if e["event"] == "postrun_result"][-1:] == ["passed"], out[-3000:]
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval"
    from harness.decide import integrity

    assert integrity.state(run)["state"] == "passed"
    # The builder on the Claude subscription, through Claude Code; research
    # and the reviewers on API keys; no switch.
    [plan] = [e for e in audit if e["event"] == "plan_call"]
    assert (plan["role"], plan["provider"], plan["outcome"]) == ("builder", "claude-code", "ok")
    rt = plan["runtime"]
    assert rt["session"] == plan["thread_id"] and rt["api_key_source"] == "none"
    assert rt["auth_method"] == "claude.ai" and rt["account"] == first["org"]
    assert rt["subagents_spawned"] == 0 and set(rt["mcp_servers"]) == {"haskap"}
    [routes] = [e for e in audit if e["event"] == "billing_routes"]
    assert routes["accounts"] == {"claude-code": first["org"]}
    assert ["builder", "anthropic/claude-sonnet-5"] in routes["plan_roles"]
    assert all(m.startswith("anthropic/") for _, m in routes["plan_roles"])
    dispatched = {e["role"] for e in audit if e["event"] == "call_dispatched"}
    assert "builder" not in dispatched and dispatched >= {"security_reviewer"}
    assert not [e for e in audit if e["event"] == "billing_transition"]
    # Every Claude request was the subscription's, and the builder's tools
    # ran in the run's sandbox, where Claude Code's sign-in is not.
    messages = first["messages"]
    assert messages and all(m["auth"] == "bearer" for m in messages)
    probe = "\n".join(json.dumps(b.get("content")) for m in messages
                      for msg in m["body"].get("messages") or []
                      for b in (msg.get("content") if isinstance(msg.get("content"), list) else [])
                      if isinstance(b, dict) and b.get("type") == "tool_result")
    assert "No such file" in probe or "Permission denied" in probe, probe[:800]
    assert "sk-ant-o" not in probe and "refreshToken" not in probe, probe[:800]
    assert "CLAUDE_CONFIG_DIR" not in probe and "ANTHROPIC_API_KEY" not in probe
    for f in run.rglob("*"):
        if f.is_file():
            assert b"sk-ant-oat01-standin" not in f.read_bytes(), f


# At a limit with no backup the run pauses and spends nothing: the whole command in
# tests/spending/test_mixed_billing_run.py (paused, saved and resumed on the plan), and on
# the pinned Claude Code in tests/subscriptions/test_claude_runtime.py.


# Checks that a confirmed limit moves the builder to Anthropic's API inside the
# allowance: dispatched, charged, handed off, and recorded as a switch for claude-code
# only.
def test_a_limit_continues_on_the_paid_backup_through_its_accounting(run_setup):
    run_setup["answers"].limit_after_tool = True
    backed = [*FIRST, {"route": "anthropic", "model": "anthropic/claude-sonnet-5"}]
    out, _code, run = _run(run_setup, backed)
    audit = _audit(run)
    [switch] = [e for e in audit if e["event"] == "billing_transition"
                and e["billed_to"] == "api_fallback"]
    assert switch["role"] == "builder" and switch["model"] == "anthropic/claude-sonnet-5"
    disp = [e for e in audit if e["event"] == "call_dispatched" and e["role"] == "builder"]
    assert disp and disp[0]["model"] == "anthropic/claude-sonnet-5"
    charged = [e for e in audit if e["event"] == "call_charged" and e["call_id"] == disp[0]["call_id"]]
    assert charged, "the continued call was charged to the allowance"
    builder_api = [r for r in run_setup["recorder"].requests if r.role and r.role.value == "builder"]
    assert builder_api and "HANDOFF" in "\n".join(builder_api[0].user)
    billing = [json.loads(x) for x in (run / "billing.jsonl").read_text().splitlines()]
    assert [b.get("route") for b in billing if b.get("to") == "api_fallback"] == ["claude-code"]
    failed = [v["invariant"] for e in audit if e["event"] == "postrun_failed" for v in e["violations"]]
    assert failed == [], (failed, out[-2000:])


# Checks that the subscription-call check fails a copy of the record with the builder's
# Claude Code evidence removed, or naming another account.
def test_a_run_whose_claude_evidence_is_removed_fails_its_integrity_check(first):
    from harness.decide import postrun

    out, code, run = first["out"], first["code"], first["run"]
    assert code == 0, out[-2000:]
    audit = _audit(run)
    stripped = [{**e, "runtime": {}} if e["event"] == "plan_call" else e for e in audit]
    spans = _jsonl(run / "spans.jsonl")
    hooks = _jsonl(run / "hooks.jsonl")
    violations, verified = postrun.check_subscription_calls(spans, stripped, hooks)
    assert [v.invariant for v in violations] == ["subscription-call-unverified"]
    assert "no evidence from Claude Code" in violations[0].detail and not verified
    wrong = [{**e, "runtime": {**e["runtime"], "account": "someone-else"}}
             if e["event"] == "plan_call" else e for e in audit]
    violations, _ = postrun.check_subscription_calls(spans, wrong, hooks)
    assert any("another Claude account" in v.detail for v in violations)
