# tests/ui/test_setup_plan_said.py
# Purpose: Checks, in a real Chrome, that the setup page says what will run and what
#   Start needs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A report the planner proposed as Research and preparation alone: the recommendation
# says it runs as Evidence-based research, and the Workflows card of Research and
# preparation says so too.
# Connections are simulated (the world of tests/ui/test_stack_ui.py); nothing runs and
# no model request is made. HASKAP_TEST_SHOTS names a directory for screenshots
# (labelled -standin).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import spec_session
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_stack_ui import (
    _page,
    world,  # noqa: F401 - fixture used by name
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("setup-plan-said")
TICKET = ("# T-1: A first-time user's view of the notes app.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nInvestigate only; "
          "change nothing. Use the app as a first-time user would.\n\n"
          "## Definition of done\n\n1. The journey's findings are reported.\n\n"
          "## Notes\n\n(none)\n")


# Writes the ticket and a ready spec session with `recommendation`, pointing to the
# ticket.
# Returns: the session id.
def _task(ui, recommendation: dict) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="look around",
                             status="ready", recommendation=recommendation)
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Scrolls `selector` into view when given and takes a screenshot named `name` when
# HASKAP_TEST_SHOTS is set; does nothing otherwise.
def _shot(page, name: str, selector: str | None = None) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)});"
                " if (e) e.scrollIntoView({block: 'center'}); return 1")
    page.js("await new Promise(r => setTimeout(r, 500)); return 1")
    page.shot(SHOTS / name)


READY = """await until(() => document.getElementById('start') && document.querySelector('ul.agent-tree')
  && !document.querySelector('ul.agent-tree[aria-busy=true]'), 60000);
  await new Promise(r => setTimeout(r, 800)); return 1"""


# A recommendation of Research and preparation alone becomes Evidence-based research
# with its note, and the Workflows card of Research and preparation says how it runs (with
# Use helpers too: its helpers are an option of the same workflow, not a workflow of their own).
@pytest.mark.parametrize("size", ["desktop"])
def test_research_alone_is_said_to_run_as_evidence_research(world, tmp_path, size):  # noqa: F811
    from harness.agents import spec as spec_mod
    from harness.agents.schemas import SpecOut
    from harness.config import load_config
    from harness.ui import team
    from harness.workflow import blueprints

    root = Path(__file__).resolve().parents[2]
    rec = spec_mod.recommendation_from(SpecOut.model_validate({
        "ready": True, "reply": "r", "setup": {"stack": ["prepare"]}}).setup,
        load_config(root / "config" / "pipeline.yaml"))
    assert rec["stack"] == ["evidence-research"] and blueprints.REPORT_NOTE in rec["notes"]
    sid = _task(world, rec)
    page = _page(world, tmp_path, size, f"/#setup/{sid}")
    try:
        page.js(READY, timeout=90)
        notes = page.js("""await until(() => document.querySelector('.warn-note'), 20000);
          return [...document.querySelectorAll('.warn-note')].map(n => n.innerText)""")
        _shot(page, f"setup-research-alone-note-{size}-standin.png", ".rec-head")
        page.js("location.hash = '#workflows/prepare';"
                " await until(() => document.querySelector('#workflow-prepare .outcome'), 30000); return 1")
        card = page.js("return document.querySelector('#workflow-prepare .outcome').innerText")
        _shot(page, f"workflow-prepare-outcome-{size}-standin.png", "#workflow-prepare .outcome")
        assert page.errors == [], page.errors
    finally:
        page.close()
    assert any("runs as Evidence-based research" in n for n in notes), notes
    assert card == team.REPORT_ALONE, card
