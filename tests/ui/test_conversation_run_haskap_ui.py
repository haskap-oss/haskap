# tests/ui/test_conversation_run_haskap_ui.py
# Purpose: Checks in a real Chrome that Haskap during a run is the same Haskap in the same
#   conversation (page/conversation_run.js, harness.haskap_agents.run_tools): "How's it going?"
#   is answered from the ledger the turn starts with; a deliverable Haskap shows is drawn beneath
#   its reply in its own viewer (a report as formatted Markdown) with Open in Deliverables, which
#   opens the Deliverables panel beside the chat; a change Haskap proposes to the running plan is
#   a card that applies when you press Apply (the run's workflow then has the step on the other
#   machine) and leaves a quiet note.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# Haskap's client is the planner stand-in (tests/support/planner_standin.py); the runs are folders
# written as the host leaves them (tests/ui/test_entry_start.py _waiting, tests/ui/
# test_run_changes.py _two_steps); nothing reaches a provider and nothing runs.

from __future__ import annotations

import json

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_entry_start import _waiting
from tests.ui.test_run_changes import _two_steps

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("conversation-run-haskap")


def _shot(page, name: str, width: int = 1280) -> None:
    if SHOTS.name:
        page.screenshot(SHOTS / name, width)


# A conversation (Haskap's first turn says hello) with run ``folder`` recorded on it, open in the
# page. Returns: its id.
def _conversation(page, folder):
    import time

    from harness.haskap_agents import planner
    from tests.support import planner_standin

    cid = page.js("""const r = await post('/api/agents/planner', {request: 'Check for secrets',
            connection: '""" + planner_standin.CONNECTION + """'});
        await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id""",
                  timeout=60)
    planner.record_run(cid, {"run_id": folder.name, "folder": str(folder), "task_version": 1,
                             "at": time.time()})
    page.js(f"location.hash = '#planner/{cid}';"
            " await until(() => document.querySelector('[data-part=run-strip]:not([hidden])'), 30000);"
            " return 1")
    return cid


SAY = """const i = document.getElementById('input');
  await until(() => !document.getElementById('send').disabled, 30000);
  i.value = TEXT; i.dispatchEvent(new Event('input', {bubbles: true}));
  document.getElementById('send').click();
  await until(() => UNTIL, 60000); await new Promise(r => setTimeout(r, 400)); return 1"""


def _say(page, text: str, until: str) -> None:
    page.js(SAY.replace("TEXT", repr(text)).replace("UNTIL", until), timeout=120)


# "How's it going?" is answered from the ledger; "Show me the report" draws it beneath Haskap's
# reply as formatted Markdown, and Open in Deliverables opens that panel beside the chat.
def test_progress_and_a_deliverable_shown_in_the_chat(journey, tmp_path, monkeypatch):
    from tests.support import planner_standin

    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    run = _waiting(state.host_runs_root, "host-20261121-110000-aaaaaa")
    standin = planner_standin.install(monkeypatch)
    standin.queue += [[("text", "Hello.")],
                      [("text", ("Well: 1 of 2 steps done, nothing failed, nothing spent yet. "
                                 "It waits for your decision."))],
                      [("call", "show_deliverable", {"deliverable": "report"}),
                       ("text", "Here it is. It found nothing.")]]
    page = _page(journey, tmp_path)
    try:
        _conversation(page, run)
        _say(page, "How's it going?", "/1 of 2 steps done/.test(document.querySelector('[data-part=np-messages]').innerText)")
        asked = standin.texts[-1]
        _say(page, "Show me the report.", "document.querySelector('[data-part=run-shown] [data-part=result] .res-body h3')")
        shown = page.js("""const c = document.querySelector('[data-part=run-shown]');
            return {head: c.querySelector('.cr-card-head').innerText, h3: c.querySelector('[data-part=result] .res-body h3').innerText,
              text: c.querySelector('[data-part=run-shown-body]').innerText,
              inReply: c.closest('.np-msg').dataset.who, reply: c.closest('.np-msg').innerText}""")
        _shot(page, "deliverable-inline-desktop.png")
        page.js("document.querySelector('[data-part=run-shown-open]').click();"
                " await until(() => document.querySelector('[data-part=run-side]:not([hidden]) [data-part=entry-run-deliverables]:not([hidden]) .er-dv-row[aria-selected=true]'), 20000); return 1")
        opened = page.js("return [location.hash, document.querySelector('[data-part=run-side] .er-dv-row[aria-selected=true]').innerText]")
        page.size(390, 844)
        page.js("document.querySelector('[data-part=run-side-close]').click(); await new Promise(r => setTimeout(r, 300)); return 1")
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        _shot(page, "deliverable-inline-phone.png", 390)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "[Ledger:" in asked and f"{run.name}: waiting" in asked and "gitleaks" in asked, asked
    assert asked.rstrip().endswith("How's it going?")
    assert shown["inReply"] == "planner" and "Here it is. It found nothing." in shown["reply"]
    assert shown["h3"] == "Report" and "All good." in shown["text"], shown
    assert "report" in shown["head"] and "Open in Deliverables" in shown["head"], shown
    assert opened[0].endswith("/deliverables") and "report" in opened[1], opened


# "Run the tests step on PC 2": Haskap's card beneath its reply; Apply moves the step in the
# run's workflow, the card says Applied and a quiet note says it.
def test_a_change_haskap_proposes_applies_from_its_card(journey, tmp_path, monkeypatch):
    from harness.host import cli
    from tests.support import planner_standin

    monkeypatch.setattr(cli, "machines", lambda: [{"id": "pc2", "label": "PC 2", "ready": True,
                                                    "why": ""}])
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    run = _two_steps(state.host_runs_root, "host-20261121-110000-bbbbbb")
    standin = planner_standin.install(monkeypatch)
    standin.queue += [[("text", "Hello.")],
                      [("call", "propose_change", {"kind": "machine", "step": "tests",
                                                   "machine": "PC 2"}),
                       ("text", "“tests” hasn't started yet, so I can move it.")]]
    page = _page(journey, tmp_path)
    try:
        _conversation(page, run)
        _say(page, "Run the tests step on PC 2 instead.",
             "document.querySelector('[data-part=run-proposal] [data-decision=approve]')")
        card = page.js("return document.querySelector('[data-part=run-proposal]').innerText")
        _shot(page, "proposal-desktop.png")
        page.js("document.querySelector('[data-part=run-proposal] [data-decision=approve]').click();"
                " await until(() => document.querySelector('[data-part=run-proposal]').dataset.status === 'approved', 20000);"
                " await until(() => [...document.querySelectorAll('[data-part=run-note]')].some(n => /PC 2/.test(n.innerText)), 20000);"
                " return 1")
        after = page.js("""return {card: document.querySelector('[data-part=run-proposal]').innerText,
            notes: [...document.querySelectorAll('[data-part=run-note]')].map(n => n.innerText)}""")
        _shot(page, "proposal-applied-desktop.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "Run “tests” on PC 2" in card and "Apply" in card and "Not now" in card, card
    assert "Applied." in after["card"], after
    assert "✓ You moved “tests” to PC 2 · the Workflow shows it there" in after["notes"], after
    wf = json.loads((run / "host" / "workflow.json").read_text(encoding="utf-8"))
    assert next(n for n in wf["nodes"] if n["id"] == "s2-gitleaks")["machine"] == "pc2"
