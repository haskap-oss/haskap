# tests/planning/test_planner_repository_and_change_task.py
# Purpose: Checks where the Task Planner's file tools work on each plan runtime: relative paths
#   are the repository's and the runtime's own directory stays private.
# Used by: pytest (scripts/run_tests.py collects it).
# Runs the real UI server and its sandboxed turn on the pinned Claude Code (Claude subscription,
# stand-in Anthropic), and on Codex and the Kimi CLI against their stand-ins.
# - Where its tools work: the planner is told the repository's path, a relative path (".",
#   "src/paginate.py") is the repository's, and its first calls list and read the repository with
#   no refusal. The runtime's own directory (.../claude-code/work) stays private: asked for by
#   absolute path, it is refused.
# - Archives: it reads inside an input archive (inspect_archive) instead of saying it cannot.
# The task check sending back a contradictory proposal, and Change task, are one journey through
# the page in tests/ui/test_change_task_ui.py.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine, sandbox
from tests.support import correction_world as cw
from tests.support.claude_standin import needs_claude_code
from tests.support.plan_standin import needs_codex
from tests.support.planner_world import (
    open_conversation,
    plan_ui_factory,
    settle,
)

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain, needs_claude_code(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# Provides plan_ui_for(route): starts the real UI on that plan's stand-in and stops every UI
# it started after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Returns: The run's hook decision records (hooks.jsonl), or [] when there is none.
def _hooks(ui, run_id: str) -> list[dict]:
    path = ui["state"].runs_root / run_id / "hooks.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# On Claude Code the planner's "." and relative reads reach the repository, an archive is read in
# place, the runtime's own directory is refused, and the hook record and the page show exactly
# that one refusal.
def test_the_planner_s_relative_paths_are_the_repository_s_and_its_own_directory_stays_private(
        plan_ui_for):
    ui, plan = plan_ui_for("claude-code")
    cw.add_inputs(ui["repo"])
    plan.world.reply = cw.repository_answer
    sid = open_conversation(ui)
    view = settle(ui, sid)
    assert view["status"] == "awaiting_human", view.get("turn")
    bodies = [m["body"] for m in plan.world.messages]
    final = bodies[-1]
    results = cw.tool_results(final)
    assert len(results) == 4, results
    listing, source, own, archive = results
    # 1. "." is the repository: its listing, no refusal.
    assert not listing["error"] and "src" in listing["text"] and str(ui["repo"]) in listing["text"]
    # 2. A relative path reads the repository's file.
    assert not source["error"] and "def total_pages" in source["text"]
    # 3. The runtime's own directory, by its absolute path: still refused.
    # (What Claude Code tells the model its working directory is: the
    # repository's path, tests/planning/test_planner_cwd.py.)
    assert cw.runtime_dir(final) == str(ui["repo"])
    assert own["error"] and "Blocked" in own["text"], own
    # 4. Inside an input archive: the STEP header, without extracting anything.
    assert not archive["error"] and "ISO-10303-21;" in archive["text"]
    assert "FILE_NAME('bracket_A12.step'" in archive["text"]
    # Told where the repository is: in its instructions, its environment and
    # first in each path tool's description (Claude Code cuts long ones).
    system = json.dumps(final.get("system"))
    assert "WHERE YOUR TOOLS WORK" in system and str(ui["repo"]) in system
    assert f"REPOSITORY: {ui['repo']}" in json.dumps(final.get("messages"))
    tools = {t["name"]: t for t in final.get("tools") or []}
    for name in ("mcp__haskap__file_editor", "mcp__haskap__inspect_archive"):
        assert tools[name]["description"].startswith(f"Repository root: {ui['repo']}.")
    # The guard's own record: the three repository calls allowed, only the
    # runtime's directory refused.
    [run_id] = view["run_ids"]
    decisions = [(h["attempted"], h["decision"]) for h in _hooks(ui, run_id)
                 if h.get("tool_name") in ("file_editor", "inspect_archive")]
    assert [d for _, d in decisions] == ["allow", "allow", "deny", "allow"], decisions
    assert decisions[0][0] == f"view {ui['repo']}", "the guard judged the repository root"
    # What the page shows: one refusal, of the runtime's own directory, after
    # the repository was listed.
    steps = view["activity"][0]["steps"]
    denied = [s for s in steps if s.get("denied")]
    assert len(denied) == 1 and "claude-code/work" in (denied[0].get("target") or ""), steps
    assert steps[0]["op"] == "list" and not steps[0].get("denied")


# ------------------------------------------------------------------ the other plan runtimes

# Returns: The function-call outputs a Codex (Responses) request carries, as text.
def _codex_outputs(body: dict) -> list[str]:
    out = []
    for it in body.get("input") or []:
        if it.get("type") == "function_call_output":
            o = it.get("output")
            out.append(o if isinstance(o, str) else json.dumps(o))
    return out


# Returns: The tool message contents a Kimi (chat) request carries, as text.
def _kimi_outputs(body: dict) -> list[str]:
    return [m["content"] if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
            for m in body.get("messages") or [] if m.get("role") == "tool"]


CALLS = ({"command": "view", "path": "."}, {"command": "view", "path": "src/paginate.py"})


# Returns: A Codex stand-in script that answers the planner's requests with the CALLS views,
#   then with the planner's answer; other requests get an "unscripted" 400.
# Side effects: Appends each planner request's tool outputs to seen.
def _codex_script(seen):
    from tests.support.plan_standin import fill
    from tests.support.planner_world import human_part, spec_fields
    from tests.support.standin_responses import call, text

    # Answers one Responses request body.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "ready" not in set(schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not the planner"}}
        outs = _codex_outputs(body)
        seen.append(outs)
        if len(outs) < len(CALLS):
            return call("file_editor", CALLS[len(outs)], namespace="mcp__haskap")
        return text(json.dumps(fill(spec_fields(human_part(body)), schema)))
    return answer


# Returns: A Kimi stand-in script that answers with the CALLS views, then with the planner's
#   answer filled to the schema quoted in the prompt.
# Side effects: Appends each request's tool outputs to seen.
def _kimi_script(seen):
    import re

    from tests.support.kimi_world import reply_call, reply_text
    from tests.support.plan_standin import fill
    from tests.support.planner_world import spec_fields

    pattern = re.compile(r"matches this JSON schema:\n(\{.*\})", re.DOTALL)

    # Answers one chat request body.
    def answer(body, n):
        texts = "\n".join(m["content"] if isinstance(m.get("content"), str) else "\n".join(
            p.get("text", "") for p in m.get("content") or [] if isinstance(p, dict))
            for m in body.get("messages") or [] if m.get("role") != "tool")
        outs = _kimi_outputs(body)
        seen.append(outs)
        if len(outs) < len(CALLS):
            name = next(t["function"]["name"] for t in body.get("tools") or []
                        if t["function"]["name"].endswith("file_editor"))
            return reply_call(name, CALLS[len(outs)])
        found = pattern.search(texts)
        schema = json.loads(found.group(1)) if found else {}
        return reply_text(json.dumps(fill(spec_fields(
            texts.rsplit("This is the conversation so far", 1)[-1]), schema)))
    return answer


# On Codex and the Kimi CLI too, "." lists the repository and a relative path reads its file,
# both allowed by the hook.
@pytest.mark.parametrize("route", [pytest.param("chatgpt", marks=needs_codex()), "kimi-code"])
def test_on_codex_and_the_kimi_cli_too_relative_paths_are_the_repository_s(plan_ui_for, route):
    ui, plan = plan_ui_for(route)
    seen: list[list[str]] = []
    if route == "chatgpt":
        plan.api.script = _codex_script(seen)
    else:
        plan.world.script = _kimi_script(seen)
    sid = open_conversation(ui)
    view = settle(ui, sid)
    assert view["status"] == "awaiting_human", view.get("turn")
    outs = max(seen, key=len)
    assert len(outs) == 2, seen
    assert "src" in outs[0] and str(ui["repo"]) in outs[0] and "Blocked" not in outs[0]
    assert "def total_pages" in outs[1]
    [run_id] = view["run_ids"]
    assert [h["decision"] for h in _hooks(ui, run_id) if h.get("tool_name") == "file_editor"] \
        == ["allow", "allow"]
