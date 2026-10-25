# tests/subscriptions/test_planner_reader_runtime.py
# Purpose: Checks the Task Planner's repository reading on a subscription route: on the Claude subscription, through the pinned Claude Code, the planner is served code search, git history and its own delegate tool, sends the repository reader, and the reader runs on the same route and model with its own read-only tools.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A conversation turn through the production path (spec.metered_run and spec.advance) against
# a local stand-in of Anthropic (tests/support/claude_standin.py); nothing reaches a provider.
# The repository is a git repository made in the test's own folder.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from harness.agents import chain as chain_mod
from harness.agents import repository_reader
from harness.agents import spec as spec_mod
from harness.config import load_config
from harness.decide import spec_session
from harness.delegation.tool import LEAD_DESCRIPTIONS
from harness.runtime import confine
from tests.subscriptions.test_planner_search_runtime import (
    claude,  # noqa: F401 - fixture
)
from tests.support.claude_standin import answer_schema, minimal, needs_claude_code
from tests.support.plan_standin import fill
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.team_world import CLAUDE2

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
pytestmark = [pytest.mark.toolchain,
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
NS = "mcp__haskap__"
QUESTION = "Where is the request timeout set, and when did it change?"
FINDING = "app.py:2 sets TIMEOUT = 30 (commit 'Raise the timeout')"


# Returns: The tool results a request carries, as text, in order.
def _results(body: dict) -> list[str]:
    return [json.dumps(b.get("content")) for m in body.get("messages") or []
            if isinstance(m.get("content"), list)
            for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]


# Returns: Whether the request is the repository reader's (its instructions are its system).
def _reader(body: dict) -> bool:
    return "REPOSITORY READER" in json.dumps(body.get("system") or "")


# A planner turn on the Claude subscription sends the repository reader with its delegate tool
# (its own description, not the builders'); the reader runs on the same route and model as a
# helper, with code search, git history and the file viewer and no terminal, editor, web or
# delegate; it searches the repository and its findings reach the planner's next request.
@needs_claude_code()
def test_on_the_claude_subscription_the_planner_sends_its_reader_on_the_same_route(
        claude, tmp_path, monkeypatch):  # noqa: F811
    from tests.support import team_world as tw

    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    for files, msg in (({"app.py": "import os\nTIMEOUT = 5\n"}, "First"),
                       ({"app.py": "import os\nTIMEOUT = 30\n"}, "Raise the timeout")):
        for rel, text in files.items():
            (repo / rel).write_text(text)
        if msg == "First":
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "add", "-A"], cwd=repo, env=env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", msg], cwd=repo, env=env, check=True)
    seen: dict = {}

    # The planner: send the reader, then ask the person. The reader: search, then findings.
    def answer(body, n):
        done = _results(body)
        names = {t.get("name") for t in body.get("tools") or []}
        if _reader(body):
            seen.setdefault("reader", names)
            if not done:
                return {"tool": NS + "code_search", "input": {"query": "TIMEOUT", "literal": True}}
            seen["search"] = done[0]
            return {"structured": minimal(answer_schema(body), value={
                "report": "Set in app.py.", "findings": [FINDING]})}
        seen.setdefault("planner", body)
        if not done:
            return {"tool": NS + "delegate", "input": {"operation": "assign", "task": QUESTION}}
        seen["back"] = done[-1]
        return {"structured": fill({"message": "asked", "ready": False, "refusal": "",
                                    "reply": "Which default should the timeout keep?"},
                                   answer_schema(body))}

    claude.reply = answer
    rts = tw.routes(monkeypatch, connected=("claude-code",))
    monkeypatch.setattr(chain_mod, "routes_now", lambda: rts)
    tickets, runs = tmp_path / "tickets", tmp_path / "runs"
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective="Make the request timeout configurable",
                             repo_path=str(repo),
                             planner={"model": CLAUDE2, "route": "claude-code",
                                      "chain": [{"route": "claude-code", "model": CLAUDE2}]})
    spec_session.append(s, "human", s.objective)
    spec_session.save(s, tickets)
    cfg = load_config(CONFIG).model_copy(update={"repo_path": repo, "runs_root": runs})

    # Advances the planner session under the metered run's tracer and ledger.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    asyncio.run(spec_mod.metered_run(session=s, run_id="spec-turn", config=cfg,
                                     config_path=CONFIG, tickets_root=tickets, drive=drive))
    done = spec_session.load(tickets, s.session_id)
    assert done.turns[-1].text == "Which default should the timeout keep?", done.turns[-1]
    planner = {t["name"]: t for t in seen["planner"]["tools"]}
    assert {NS + "code_search", NS + "git_history", NS + "delegate"} <= set(planner), planner
    assert planner[NS + "delegate"]["description"].startswith(LEAD_DESCRIPTIONS["spec"][:60])
    assert "integrate" not in planner[NS + "delegate"]["description"]
    assert {NS + "code_search", NS + "git_history", NS + "file_editor"} <= seen["reader"]
    assert not seen["reader"] & {NS + "terminal", NS + "delegate", NS + "web_search",
                                 NS + "fetch_url", "WebSearch", "Bash"}
    assert "app.py" in seen["search"] and FINDING in seen["back"]
    lines = repository_reader.turn_lines(runs / "spec-turn")
    assert [(x["question"], x["status"], x["findings"]) for x in lines] == [(QUESTION, "done", 1)]
    assert (lines[0]["route"], lines[0]["model"]) == ("claude-code", CLAUDE2)
    calls = [json.loads(x) for x in (runs / "spec-turn" / "audit.jsonl").read_text().splitlines()
             if '"plan_call"' in x]
    assert sorted(c["role"] for c in calls) == ["helper", "spec", "spec"] or \
        sorted({c["role"] for c in calls}) == ["helper", "spec"], calls
    assert all(c["provider"] == "claude-code" for c in calls), calls
