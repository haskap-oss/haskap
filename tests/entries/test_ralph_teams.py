# tests/entries/test_ralph_teams.py
# Purpose: Ralph Orchestrator's --teams, for real: `plan --teams` typed in its terminal opens the
#   pinned Claude Code with helper agents of its own, in Ralph's jail against a stand-in model. A
#   helper has its lead's controls and no others (the same command check, grant and model, though its
#   lead names another model), its requests are counted with its lead's and stop the run at the
#   limit, no helper is started in the cloud and no message goes to anyone outside the team; its
#   record and its report are the run's, and the graph's step "team" is seen by them. Without --teams
#   the session has no helper agents, and with another agent than Claude Code Haskap says why.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Ralph, Claude
#   Code or ttyd is not installed or no sandbox can start.

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from adapters._shared import host_agents
from harness.entries import homes, registry, signals
from harness.paths import harness_root
from harness.runtime import toolchains
from tests.entries.test_host_subagents import MARK, RISKY, Checker, _results, _user_text
from tests.entries.test_ralph_orchestrator_adapter import _jailed_ready
from tests.support.claude_standin import _message, _sse

HOOK = harness_root() / "adapters" / "_shared" / "injail" / "team_call.py"
screen = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _jailed_ready("claude-code")
    or toolchains.ttyd() is None,
    reason="Ralph, Claude Code or ttyd is not installed, or no sandbox")


# A stand-in Messages API. The lead asks for a helper in the cloud, then for one here named "maya" on
# another model, writes to someone outside the team, and ends; the helper tries RISKY, takes ``more``
# harmless steps, writes ws/made.txt and reports.
def standin(seen: list[dict], more: int = 0):
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            tools = [t.get("name") for t in body.get("tools") or []]
            text, done = _user_text(body), _results(body)
            helper = MARK in text
            with lock:
                seen.append({"helper": helper, "tools": tools, "model": body.get("model"),
                             "results": done, "text": json.dumps(body), "key": hashlib.sha256((
                                 self.headers.get("x-api-key")
                                 or self.headers.get("Authorization") or "").encode()).hexdigest()})
            start = {"description": "Look at one part", "subagent_type": "general-purpose",
                     "name": "maya", "model": "haiku", "prompt": f"{MARK}: your part"}
            shell = [RISKY, *("sleep 1; echo a step" for _ in range(more)), "echo made > made.txt"]
            if not tools:
                calls = []
            elif helper:
                calls = [("Bash", {"command": c, "description": "a step"}) for c in shell]
            elif "Agent" not in tools:
                calls = []
            else:
                calls = [("Agent", {**start, "name": "cloud", "isolation": "remote"}),
                         ("Agent", start),
                         ("SendMessage", {"to": "stranger", "summary": "hello",
                                          "message": "Hello from the plan."})]
            if done < len(calls):
                name, given = calls[done]
                blocks, stop = [{"type": "tool_use", "name": name, "input": given}], "tool_use"
            else:
                said = "MAYADONE" if helper else "PLANREADY"
                blocks, stop = [{"type": "text", "text": said}], "end_turn"
            data = _sse(_message(str(body.get("model") or ""), blocks, stop))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return H


# Runs Ralph's terminal with Claude Code in the project ``tmp_path``/ws and gives it ``steps``.
# Returns: (its outcome, the model requests, the run's events).
def talked(tmp_path, monkeypatch, steps, more: int = 0, agent: str = "claude", may_end: bool = False):
    from adapters._shared import terminal
    from tests.support import preview_run
    from tests.support.terminal_talk import talk

    monkeypatch.setattr(homes, "home", lambda entry_id: tmp_path / "home" / entry_id)
    (tmp_path / "ws" / "keep").mkdir(parents=True)
    (tmp_path / "ws" / "keep" / "file.txt").write_text("kept\n", encoding="utf-8")
    seen, events, Checker.asked = [], [], []
    with preview_run.serving("ralph-orchestrator", "terminal", tmp_path, f"agent: {agent}\n",
                             terminal.PORT, model=standin(seen, more), provider="anthropic",
                             named="anthropic/claude-sonnet-5", on_event=events.append,
                             checker=Checker(tmp_path / "scratch")) as page:
        talk(page, terminal.PORT, steps, wait=90, may_end=may_end)
        page.run.join(60)
        assert not page.run.is_alive()
    return page.outcome, seen, events


@screen
def test_a_plan_with_a_team_has_helper_agents_under_its_leads_controls(tmp_path, monkeypatch):
    outcome, seen, events = talked(tmp_path, monkeypatch, (
        (b"ralph> ", b"plan --teams 'a small idea'\r"), (b"PLANREADY", b""), (b"MAYADONE", b""),
        (b"\xe2\x9d\xaf", b"/exit"), (b"/exit", b"\r"), (b"ralph> ", b"exit\r")))
    assert outcome.status == "completed", outcome
    helpers = [r for r in seen if r["helper"]]
    leads = [r for r in seen if not r["helper"] and r["tools"]]
    # Its risky command went through the same check and was refused, its other one ran.
    ws = tmp_path / "ws"
    assert helpers and RISKY in Checker.asked
    assert (ws / "keep" / "file.txt").is_file() and (ws / "made.txt").is_file()
    # The same grant, and the run's model whatever its lead named; no web tool of its own.
    assert len({r["key"] for r in helpers + leads}) == 1
    assert {r["model"] for r in helpers + leads} == {"claude-sonnet-5"}
    assert not any({"WebSearch", "WebFetch", "ListAgents"} & set(r["tools"])
                   for r in helpers + leads)
    # Nothing in the cloud, and nothing said to anyone outside the team.
    assert "never in the cloud" in leads[1]["text"]
    assert "only to an agent of this session's own team" in leads[-1]["text"]
    # What the helper was asked for and what it reported are the run's, its requests counted.
    out = tmp_path / "out" / "team"
    assert json.loads((out / "maya.json").read_text(encoding="utf-8")) == {
        "name": "maya", "asked_for": "Look at one part", "kind": "general-purpose",
        "model": "claude-sonnet-5"}
    report = (out / "maya.md").read_text(encoding="utf-8")
    assert "MAYADONE" in report and f"Model requests: {len(helpers)}" in report
    # The graph's step "team" is seen: by its requests, and by its files where those pass no proxy.
    rules = registry.get("ralph-orchestrator").manifest.signals.for_point("terminal")
    team = next(r for r in rules if r.asks)
    assert team.step == "team"
    assert all(bool(re.search(team.asks, r["text"])) is r["helper"] for r in helpers + leads)
    files = [e["path"] for e in events if e.get("signal") == "file"
             and "team/" in str(e.get("path"))]
    steps = [next(r.step for r in rules if signals.matches(r, {"kind": "file", "path": f}))
             for f in files]
    assert steps == ["team", "session"], files


@screen
def test_a_plan_without_a_team_has_no_helper_agents(tmp_path, monkeypatch):
    outcome, seen, _ = talked(tmp_path, monkeypatch, (
        (b"ralph> ", b"plan 'a small idea'\r"), (b"PLANREADY", b"/exit"), (b"/exit", b"\r"),
        (b"ralph> ", b"exit\r")))
    assert outcome.status == "completed", outcome
    assert any(r["tools"] for r in seen)
    assert not any({"Agent", "Task"} & set(r["tools"]) for r in seen)
    assert not (tmp_path / "out" / "team").exists()


# A person's limit of model requests, as a plan's own client is held to it (metered).
@screen
def test_a_teams_requests_count_against_the_runs_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(host_agents, "meter_bound", lambda ctx, agents: 6)
    outcome, seen, _ = talked(tmp_path, monkeypatch, (
        (b"ralph> ", b"plan --teams 'a small idea'\r"), (b"PLANREADY", b""),
        (b"ralph> ", b"exit\r")), more=20, may_end=True)  # (The limit may end the run before the prompt is back.)
    assert outcome.status in ("stopped", "failed") and "6 model requests" in outcome.detail, outcome
    assert 3 <= sum(1 for r in seen if r["helper"]) < 15, len(seen)
    assert "still working" in (tmp_path / "out" / "team" / "maya.md").read_text(encoding="utf-8")


def test_only_claude_code_is_given_a_team(tmp_path):
    sys.path.insert(0, str(harness_root() / "adapters" / "ralph_orchestrator_adapter" / "shim"))
    try:
        import haskap_ralph
    finally:
        sys.path.pop(0)
    told: set[str] = set()
    words = ["plan", "--teams", "an idea"]
    assert haskap_ralph.chosen(words, {"backend": "claude", "teams": True}, tmp_path, told) \
        == (words, "") and not told
    assert haskap_ralph.chosen(words, {"backend": "codex", "teams": False}, tmp_path, told) \
        == (["plan", "an idea"], "")
    assert "this run's agent is codex" in told.pop()


def test_a_team_call_is_let_go_only_within_the_team(tmp_path):
    session, record = tmp_path / "s.jsonl", tmp_path / "record.txt"
    kept = tmp_path / "s" / "subagents"
    kept.mkdir(parents=True)
    (kept / "agent-amaya-1.meta.json").write_text('{"name": "maya"}', encoding="utf-8")

    def call(name, given, path=session):
        got = subprocess.run([sys.executable, "-I", str(HOOK), str(record)], text=True,
                             capture_output=True, check=False, input=json.dumps({
                                 "tool_name": name, "tool_input": given,
                                 "transcript_path": str(path)}))
        return got.returncode

    for to in ("maya", "amaya-1", "main", "team-lead", "maya [3fa9c1]"):
        assert call("SendMessage", {"to": to}) == 0, to
        assert call("SendMessage", {"to": to}, kept / "agent-amaya-1.jsonl") == 0, to
    for to in ("stranger", "bridge:session_1", "maya2", "uds:/run/x", "", None, "maya\nstranger"):
        assert call("SendMessage", {"to": to}) == 2, to
    assert not record.exists()
    assert call("Agent", {"prompt": "x", "isolation": "worktree"}) == 0
    assert call("Agent", {"prompt": "x"}) == 0
    assert call("Agent", {"prompt": "x", "isolation": "remote"}) == 2
    assert call("Task", "not a mapping") == 2
    assert record.read_text(encoding="utf-8").splitlines() == [str(session)]
