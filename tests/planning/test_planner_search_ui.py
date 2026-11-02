# tests/planning/test_planner_search_ui.py
# Purpose: Checks the Task Planner's web search through the real UI on the Claude subscription.
# Used by: pytest (scripts/run_tests.py collects it).
# A subscription-only installation runs each planner turn in its sandboxed child with the plan
# broker outside it, the pinned Claude Code against a local stand-in of Anthropic. The supervisor
# decides the turn's search permission where the settings can be read, grants the plan's own
# search to the broker for that turn and hands the sandboxed turn the settings. The search is on
# the turn's record, shown in the conversation as one line, and the page the answer cited is in
# the written task's notes. HASKAP_TEST_SHOTS names a directory for screenshots (labelled
# -standin). Nothing reaches a provider.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import ticket_doc
from harness.runtime import confine, sandbox
from harness.runtime import search_settings as ss
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.claude_standin import (
    answer_schema,
    needs_claude_code,
    web_search_answer,
)
from tests.support.plan_standin import fill
from tests.support.planner_world import (
    SETUP,
    TICKET,
    api,
    open_conversation,
    plan_ui_factory,
    settle,
)
from tests.support.shots import shots_folder

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6"),
              pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("planner-search-ui")
QUERY = "httpx latest release"
PYPI = "https://pypi.org/project/httpx/"
LATEST = "Which is the latest version of httpx? Pin it in requirements.txt."
REFACTOR = "Refactor src/paginate.py: split total_pages into two smaller functions."


# Provides plan_ui_for(route): starts the real UI on that plan's stand-in and stops every UI
# it started after the test.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Scripts the stand-in Anthropic: answers a web_search tool request with two results (one cited),
# asks for WebSearch once when it is offered, then returns the written task.
# Side effects: Appends "search" or the offered tool names to seen on each request.
def _script(plan, seen: list):
    # Answers one request body for the stand-in (n is the request number, unused).
    def answer(body, n):
        tools = body.get("tools") or []
        if any(str(t.get("type") or "").startswith("web_search") for t in tools):
            seen.append("search")
            return web_search_answer(QUERY, [{"title": "httpx · PyPI", "url": PYPI},
                                             {"title": "a mirror", "url": "https://example.org/m"}],
                                     "httpx 0.28.1 is the latest release.", cited=[PYPI])
        names = [t.get("name") for t in tools]
        seen.append(names)
        acted = any(isinstance(m.get("content"), list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in m["content"])
            for m in body.get("messages") or [])
        if "WebSearch" in names and not acted:
            return {"tool": "WebSearch", "input": {"query": QUERY}}
        return {"structured": fill({"message": "done", "ready": True, "refusal": "",
                                    "reply": "The task is written.", "ticket": TICKET,
                                    "setup": SETUP,
                                    "notes": f"httpx 0.28.1 is the latest release ({PYPI})."},
                                   answer_schema(body))}

    plan.world.reply = answer


# Opens the conversation in headless Chrome and asserts the search shows as one line,
# "Searched: <query> (2 results)", with no page errors.
# Side effects: With HASKAP_TEST_SHOTS set, saves desktop and phone screenshots.
def _shown(ui, tmp_path, sid):
    from tests.support.browser import Page

    for name, size in (("desktop", (1440, 900)), ("phone", (390, 844)))[:2 if SHOTS.name else 1]:
        page = Page(tmp_path / f"chrome-{name}", width=size[0], height=size[1])
        try:
            signin.open_signed_in(page, ui, f"/#session/{sid}")
            page.js("await until(() => document.querySelector('[data-part=turn-searches]'), 30000);"
                    " document.querySelector('[data-part=turn-searches]').scrollIntoView({block: 'center'});"
                    " await new Promise(r => setTimeout(r, 500)); return 1")
            line = page.js("return document.querySelector('[data-part=turn-searches]').innerText")
            assert line == f"Searched: {QUERY} (2 results)", line
            if SHOTS.name:
                SHOTS.mkdir(parents=True, exist_ok=True)
                time.sleep(0.2)
                page.shot(SHOTS / f"conversation-searched-{name}-standin.png")
            assert page.errors == [], page.errors
        finally:
            page.quit()


# A latest-version request makes one plan search in the sandboxed turn: it is on the run's
# research record as the planner's own, its cited page is in the task's notes, and the page shows it.
@needs_claude_code()
def test_a_latest_version_request_searches_on_the_plan_in_the_sandboxed_turn(
        plan_ui_for, tmp_path):
    ui, plan = plan_ui_for("claude-code")
    # The Task Planner follows its own Agent profile; no global switch is needed.
    status, _out = api(ui, "POST", "/api/web-search/profile", {"profile": "spec", "mode": "auto"})
    assert status == 200 and ss.current().mode_of("spec") == "auto"
    seen: list = []
    _script(plan, seen)
    sid = open_conversation(ui, LATEST)
    done = settle(ui, sid)
    assert done["status"] == "ready", (done["status"], done.get("problems"), done.get("turn"))
    assert "WebSearch" in seen[0] and seen.count("search") == 1, seen
    [act] = done["activity"]
    assert act["searches"] == [{"query": QUERY, "results": 2, "route": "claude-code",
                                "ok": True, "reason": ""}]
    rows = [json.loads(x) for x in (ui["state"].runs_root / act["run_id"] / "research.jsonl")
            .read_text().splitlines()]
    assert [(r["agent"], r["via"]) for r in rows if r["kind"] == "search"] == [("spec", "own")]
    assert [w["url"] for w in done["web_sources"]] == [PYPI]
    notes = ticket_doc.parse(Path(done["ticket_path"]).read_text())[0].notes
    assert PYPI in notes and "untrusted" in notes
    _shown(ui, tmp_path, sid)


# Search turned off on the Task Planner profile: the sandboxed turn is offered no WebSearch and
# records no search or web sources.
@needs_claude_code()
def test_off_on_the_task_planner_profile_gives_the_sandboxed_turn_no_search(
        plan_ui_for, tmp_path):
    ui, plan = plan_ui_for("claude-code")
    status, _out = api(ui, "POST", "/api/web-search/profile", {"profile": "spec", "mode": "off"})
    assert status == 200 and ss.current().mode_of("spec") == "off"
    seen: list = []
    _script(plan, seen)
    done = settle(ui, open_conversation(ui, LATEST))
    assert done["status"] == "ready"
    assert "WebSearch" not in seen[0] and "search" not in seen, seen
    assert done["activity"][0]["searches"] == [] and not done.get("web_sources")
