# tests/ui/test_picker_order_ui.py
# Purpose: Checks that a team's API spending shows only where paid routes exist, through the
#   real page in Chrome. (The order of an agent's model choices, subscriptions first, is
#   tests/providers/test_picker_order.py's; the editor's pickers that drew it are gone.)
# Used by: pytest (scripts/run_tests.py collects it).
#
# Team page: a team on subscriptions only has no API spending section, no forecast and
# nothing to approve; one paid API backup shows one API spending limit for the whole
# run, and Start waits for it.
# Run header: recorded API spend is shown against the run's limit, apart from
# subscription usage, which is never in dollars. A conversation's API spend says the
# confirmed spend apart from what is held for requests whose usage was not reported.
# The connections are simulated (tests/support/team_world.routes): the Claude
# subscription, ChatGPT plan, Kimi Code (HighSpeed refused for this account), the GLM
# Coding Plan, and OpenAI, Anthropic and Kimi Platform API keys. Nothing is sent to any
# provider. HASKAP_TEST_SHOTS names a directory for screenshots at desktop size.

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("picker-order-ui")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
HS = "kimi-for-coding-highspeed"
REFUSED = {HS: {"problem": "plan", "limited": True,
                "reason": "Not included in your Kimi Code plan: Kimi refused it for this account."}}
FULL = ("claude-code", "chatgpt", "kimi-code", "glm-coding", "openai", "anthropic", "kimi")
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
GPT = {"route": "chatgpt", "model": "openai/gpt-5.6-sol"}
GLM = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
API_BACKUP = {"route": "anthropic", "model": "anthropic/claude-opus-5"}

TICKET = ("# T-1: Add a CSV export.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nNo export.\n\n"
          "## Expected files\n\n- src/export.py\n- tests/test_export.py\n\n"
          "## Definition of done\n\n1. Export writes a CSV. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# Makes every route in FULL connected, with Kimi Code refusing the HighSpeed model for
# this account.
# Returns: the routes mapping from team_world.routes.
def _routes(monkeypatch):
    r = tw.route("kimi-code")
    kimi = accounts.Route(adapter=r.adapter, connected=True, permitted=True, state="ready",
                          model_limits=REFUSED)
    return tw.routes(monkeypatch, connected=FULL, **{"kimi-code": kimi})


# The journey UI with every agent profile saved on a subscription and no API route:
# builders, Haskap, the test engineer and vision profiles on the Claude
# subscription, reviewers on the ChatGPT plan, the rest on the GLM Coding Plan.
# Returns: the journey dict plus its monkeypatch.
@pytest.fixture
def world(journey, monkeypatch):
    _routes(monkeypatch)
    for d in ap.PROFILES:
        ap.clear(d.id)
    for d in ap.PROFILES:
        pick = (GPT if d.id.startswith("reviewer") or d.id == "lead-reviewer"
                else SONNET if "builder" in d.id or "vision" in d.needs or d.id in ("spec", "test-engineer")
                else GLM)
        ap.save(d.id, pick, [])
    return {**journey, "monkeypatch": monkeypatch}


# Opens a signed-in Chrome page of the given size at `path`.
# Returns: the Page.
def _page(ui, tmp_path, size, path, name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"{name}-{size}", width=w, height=h)
    signin.open_signed_in(page, ui, path)
    return page


# When HASKAP_TEST_SHOTS is set, scrolls `selector` (if given) to the top of the chat or
# the window and saves a screenshot under SHOTS.
def _shot(page, name, selector=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if selector:
        page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
                " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 8;"
                " else if (e) e.scrollIntoView({block: 'start'});"
                " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.3)
    page.shot(SHOTS / name)


# Writes the ticket TICKET and a ready conversation with Haskap pointing at it.
# Returns: the conversation's session id.
def _task(ui) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export",
                             status="ready", recommendation={})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Writes a simulated team run's records: its audit (run start plus `records`) and a
# saved workflow with these agents and allowance approval.
# Returns: the run folder.
def _team_run(root: Path, run_id: str, agents: dict, approved, *records) -> Path:
    from tests.support import audit_fixture as F

    run = root / "runs" / run_id
    F.write(run, F.run_start(), *records)
    params = {"stack": ["prepare", "implement", "independent-review"],
              "builders": 1, "specialists": [], "max_rounds": 3,
              "run_usd": 40, "on_threshold": "checkpoint", "reserve_pct": 10,
              "allowance_approved": approved, "on_chain_exhausted": "pause", "sharing": [],
              "search_mode": "disable", "agents": agents}
    (run / "workflow.json").write_text(json.dumps({"version": 4, "id": "wf", "parameters": params}))
    return run


HEADER = """const s = document.querySelector('[data-part=run-spend]');
    return {text: s ? s.innerText : '', api: s ? s.dataset.api : '',
            costs: !!document.getElementById('cost-basis')}"""


CONVERSATION_SPEND = """const c = document.querySelector('[data-part=conversation-spend]'),
    n = document.querySelector('[data-part=conversation-limit]');
  return {line: c ? c.innerText : null, note: n ? n.innerText : null,
          W: document.documentElement.clientWidth, scroll: document.documentElement.scrollWidth}"""


# A conversation with Haskap one of whose API requests had no usage report, near its API
# spending limit: the line under the composer and the note above the messages say the
# confirmed spend apart from what is held, and the held part is never said as money charged.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_conversation_shows_confirmed_spend_apart_from_what_is_held_for_unreported_usage(
        world, tmp_path, size):
    state = world["state"]
    allowance = state.allowance_for(state.conversation_mode(""))
    assert allowance, "the configuration gives a conversation an API spending limit"
    tickets = Path(state.tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="add export")
    spec_session.append(s, "human", "Add a CSV export.")
    spec_session.append(s, "spec", "Which file should hold it?")
    total, held = round(allowance * 0.9, 2), round(allowance * 0.6, 2)
    s.spend_usd, s.spend_unreported_usd = total, held
    spec_session.save(s, tickets)
    page = _page(world, tmp_path, size, "/#session/" + s.session_id)
    try:
        page.js("await until(() => document.querySelector('[data-part=conversation-spend]')"
                " && document.querySelector('[data-part=conversation-limit]'), 30000); return 1")
        got = page.js(CONVERSATION_SPEND)
        _shot(page, f"conversation-spend-held-for-unreported-{size}-simulated.png",
              "[data-part=conversation-limit]")
        page.js("document.querySelector('[data-part=conversation-spend]').scrollIntoView({block: 'end'});"
                " await new Promise(r => setTimeout(r, 300)); return 1")
        _shot(page, f"conversation-spend-line-{size}-simulated.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    money = lambda v: f"${v:,.2f}"
    assert got["line"] == (f"API spend: {money(total - held)} spent (confirmed) · up to {money(held)} more "
                           "held for calls whose usage was not reported."), got
    assert got["note"] == (f"This conversation has used {money(total)} of its {money(allowance)} API "
                           f"spending limit: {money(total - held)} confirmed, and up to {money(held)} held "
                           "for requests whose usage was not reported (not confirmed spending)."), got
    assert got["scroll"] <= got["W"], got
