# tests/journeys/test_project_aware_planning.py
# Purpose: Journey F, project-aware planning: a new conversation in a project gets the
#   project's earlier decisions, and its Proposed plan says once which project conversations the
#   plan used, with only that project's sources; another project's words reach neither the
#   planner's request nor the page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A subscription-only installation (tests/support/planner_world.plan_ui) runs the planner turn
# in its sandboxed child; the pinned Claude Code answers from a local Anthropic stand-in scripted
# by tests/support/project_world.planner, which reads the PROJECT CONTEXT it is sent and cites it.
# Every project and conversation is a synthetic record in the test's own folders.

from __future__ import annotations

import time
import uuid
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import project_world as pw
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.claude_standin import needs_claude_code
from tests.support.planner_world import TICKET, api, plan_ui_factory, settle

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow, pytest.mark.toolchain, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

MINE = "Export CSV with a header row and RFC 4180 quoting."
OTHER = "Export uses semicolons as the field separator."


# Provides plan_ui_for(route): starts the real UI on that plan's stand-in and stops it after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    yield from plan_ui_factory(tmp_path, monkeypatch)


# Two projects with an earlier decision each about the export; a new conversation started in the
# first: its planner request holds this project's decision, never the other's; the card's header
# says "Used context from 1 project conversation." once (not under the reply too), its sheet
# lists only this project's conversation, and the other project's words are nowhere on the page.
@needs_claude_code()
def test_a_plan_made_in_a_project_says_once_what_it_used_and_nothing_of_another(plan_ui_for, tmp_path):
    from tests.support.browser import Page

    ui, plan = plan_ui_for("claude-code")
    root = Path(ui["state"].tickets_root)
    pid, other = pw.project(root, "Exports"), pw.project(root, "Elsewhere")
    pw.conversation(root, "spec-export-mine", "Decide the export format.", pid=pid,
                    replies=["Decided: " + MINE])
    pw.conversation(root, "spec-export-other", "Decide the export format.", pid=other,
                    replies=["Decided: " + OTHER])
    time.sleep(1.1)
    seen: list[str] = []
    pw.planner(plan, lambda text, refs: pw.ready(
        {**TICKET, "problem": "Add a CSV export: " + MINE},
        *[r for r, line in refs.items() if "RFC 4180" in line]), seen)
    status, out = api(ui, "POST", "/api/session", {"objective": "Add the CSV export now.",
                                                   "project_id": pid,
                                                   "request_id": "req-" + uuid.uuid4().hex})
    assert status == 202, out
    view = settle(ui, out["session_id"])
    assert view["status"] == "ready", view.get("turn")
    sid = view["session_id"]
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, ui, f"/#session/{sid}")
        page.js("await until(() => document.getElementById('plan-start')"
                " && document.querySelector('#plan-card .plan-hd [data-part=context-used]'), 120000); return 1",
                timeout=150)
        got = page.js("""return {label: document.querySelector('#plan-card .plan-hd [data-part=context-used]').innerText,
            all: document.querySelectorAll('[data-part=context-used]').length, page: document.body.innerText}""")
        page.js("document.querySelector('#plan-card [data-part=context-used]').click();"
                " await until(() => document.querySelector('[data-part=context-sources]')); return 1")
        sheet = page.js("""return {sources: [...document.querySelectorAll('[data-part=context-source]')].map(s => s.innerText),
            text: document.querySelector('[data-part=context-sources]').innerText}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    request = seen[-1]
    assert "RFC 4180" in request and "semicolons" not in request, request[-2000:]
    assert got["label"] == "Used context from 1 project conversation." and got["all"] == 1, got
    assert len(sheet["sources"]) == 1 and "RFC 4180" in sheet["text"], sheet
    assert "semicolons" not in got["page"] and "semicolons" not in sheet["text"]
