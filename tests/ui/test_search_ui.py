# tests/ui/test_search_ui.py
# Purpose: Checks web search on the pages in Chrome: Agent profiles, the task's team
#   review and Start, Model providers and a run's Activity.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_search_backend_ui.py (_page, _shot, pytestmark, world),
#   tests/ui/test_search_connection_box.py (CONTROL, SETTLED, _page, _task),
#   tests/ui/test_search_strict_ui.py (_page, _shot, world).
#
# All of them read the one search record (harness.research.routes, viewed by
# harness.ui.search_view and page/search.js).
# The connections are SIMULATED (tests.support.team_world): the Claude subscription,
# Kimi Code and the ChatGPT plan ready, the GLM Coding Plan turned off, a Kimi Platform
# key held; Research saved on the Kimi Platform API, every other agent on the Claude
# subscription. Nothing is sent to any provider: every search backend and runtime launch
# is watched, and choosing or saving a search connection must start none.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin).

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.research import routes
from harness.runtime import agent_profiles as ap
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("search-ui")
OPUS = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
KIMI_K3 = {"route": "kimi", "model": "kimi/kimi-k3"}
TEAM = {"spec": OPUS, "research": KIMI_K3, "builder": OPUS, "lead-builder": OPUS,
        "builder-helper": OPUS, "reviewer-security": OPUS, "reviewer-architecture": OPUS,
        "coordinator": OPUS, "test-engineer": OPUS, "documentation": OPUS,
        "dependency-check": OPUS, "escalation": OPUS}
CLAUDE_SEARCH = "Claude subscription search (Claude Code WebSearch)"
RUNTIMES = ("codex", "claude", "kimi")


# Installs the simulated connections: Claude Code, Kimi Code, the ChatGPT plan and the
# Kimi Platform connected, the GLM Coding Plan switched off.
# Returns: the route states from team_world.routes.
def _routes(monkeypatch):
    off = dataclasses.replace(tw.route("glm-coding"), switch=False)
    return tw.routes(monkeypatch, connected=("claude-code", "kimi-code", "chatgpt", "kimi"),
                     **{"glm-coding": off})


# The journey's UI on the simulated connections with TEAM's profiles saved, paid search
# enabled and Research's search on.
# Every search backend's search method is replaced by one that records the call and
# fails, and every runtime launch (codex, claude, kimi) is recorded.
# Returns: the journey dict plus the monkeypatch, the routes and the recorded searches
# list.
@pytest.fixture
def world(journey, monkeypatch):
    rts = _routes(monkeypatch)
    for d in ap.PROFILES:
        ap.clear(d.id)
    for pid, s in TEAM.items():
        ap.save(pid, s, [], rts=rts)
    # Research searches by its profile (On), and paid search may be chosen for
    # a run (Settings → Web search), as these checks assume.
    from harness.runtime import search_settings

    search_settings.save({"paid_enabled": True})
    search_settings.save_profile("research", "on")
    searches: list[str] = []
    from harness.research import helper_search, search

    for mod in (search, helper_search):
        for name in dir(mod):
            cls = getattr(mod, name)
            if isinstance(cls, type) and cls.__module__ == mod.__name__ and "search" in vars(cls):
                # Records the search class's name and fails the test: no search may
                # start.
                def watched(self, *a, _n=f"{mod.__name__}.{name}", **k):
                    searches.append(_n)
                    raise AssertionError("a search was started")
                monkeypatch.setattr(cls, "search", watched)
    real = subprocess.Popen.__init__

    # Records a runtime launch before calling the real Popen.__init__.
    def popen(self, args, *a, **k):
        argv = [args] if isinstance(args, (str, bytes)) else list(args or [])
        if argv and any(Path(str(argv[0])).name.startswith(r) for r in RUNTIMES):
            searches.append("launch " + Path(str(argv[0])).name)
        return real(self, args, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    return {**journey, "monkeypatch": monkeypatch, "rts": rts, "searches": searches}


# Opens a signed-in Chrome page at path.
# Returns: the Page.
def _page(ui, tmp_path, path, size=(1440, 900)):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=size[0], height=size[1])
    signin.open_signed_in(page, ui, path)
    return page


# Takes a screenshot named name, scrolled to selector, when HASKAP_TEST_SHOTS is set;
# does nothing otherwise.
def _shot(page, name, selector):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"const e = document.querySelector({json.dumps(selector)}), c = document.getElementById('chat');"
            " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 60;"
            " else if (e) e.scrollIntoView({block: 'start'});"
            " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.2)
    page.shot(SHOTS / name)


# GETs path from the UI with the world's session.
# Returns: the decoded JSON reply.
def _api(ui, path):
    import urllib.request

    req = urllib.request.Request(ui["base"] + path)
    req.add_header("X-Haskap-Session", ui["session"])
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


CONTROL = """const c = document.getElementById(%s); if (!c) return null;
  return {selected: c.dataset.selected, now: c.querySelector('[data-part=search-now]').innerText,
    route: c.querySelector('[data-part=search-now]').dataset.route,
    billing: c.querySelector('[data-part=search-now]').dataset.billing || '',
    warning: (c.querySelector('[data-part=search-paid-warning]') || {}).innerText || '',
    limitation: (c.querySelector('[data-part=search-limitation]') || {}).innerText || '',
    alts: [...c.querySelectorAll('[data-part=search-alternative]')].map(b => b.dataset.route),
    blocked: (c.querySelector('[data-part=search-blocked]') || {}).innerText || '',
    options: [...c.querySelectorAll('[data-part=search-option]')].map(li => ({route: li.dataset.route,
      ok: !li.querySelector('input').disabled, text: li.innerText}))}"""


# The preferred fallback search connection is one control in Settings → Web search:
# its choices, a turned-off route and saving without a search are checked in
# tests/ui/test_web_search_policy_ui.py.


TICKET = ("# T-1: Compare CSV libraries.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nPick a CSV library.\n\n"
          "## Expected files\n\n- src/export.py\n\n"
          "## Definition of done\n\n1. The choice cites current sources.\n\n## Notes\n\n(none)\n")


# Writes the CSV-library ticket and a ready Task Planner session whose recommendation
# adds rec.
# Returns: the session id.
def _task(ui, **rec) -> str:
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="csv",
                             status="ready", recommendation={"stack": ["prepare", "implement", "independent-review"], **rec})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


SETTLED = ("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector("
           "'ul.agent-tree[aria-busy=true]') && document.getElementById('run-search'), 90000); return 1")


# Waits until the run's search control has selected route and the team tree is no longer
# busy.
def _settle(page, route):
    page.js("await until(() => { const c = document.getElementById('run-search'); return c && c.dataset.selected === "
            + json.dumps(route) + " && !document.querySelector('ul.agent-tree[aria-busy=true]'); }, 30000); return 1")


# On the team review, Automatic gives Research the ChatGPT plan's search; choosing paid
# Kimi Platform search shows the paid warning once; choosing the Claude subscription
# gives the same included-usage words on the card, the control and the providers card;
# no search or runtime starts.
@pytest.mark.usefixtures("web_search_on")
def test_team_review_paid_warning_and_subscription_status(world, tmp_path):
    sid = _task(world)
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        card = page.js("return document.getElementById('agent-search-research').innerText")
        # Automatic: a subscription that can search serves Research.
        assert ("Searches through ChatGPT plan search (Codex). Included in your ChatGPT plan "
                "usage.") in card, card
        got = page.js(CONTROL % json.dumps("run-search"))
        # The box says that same route; no "cannot search" with Eligible-instead
        # buttons for an agent that has one.
        assert got["selected"] == "" and got["alts"] == [] and got["limitation"] == "", got
        assert "Research: Automatic → ChatGPT plan search (Codex)" in got["now"], got
        before = list(world["searches"])
        # Paid Kimi Platform search, chosen for this run: the warning, once.
        page.click("#run-search-change")
        page.click("#run-search-opt-kimi")
        _settle(page, "kimi")
        got = page.js(CONTROL % json.dumps("run-search"))
        assert got["warning"] == routes.PAID_WARNING, got
        assert got["billing"] == "api" and "Paid: Kimi Platform API, counts against this run's API spending cap." in got["now"]
        _shot(page, "search-paid-kimi-platform-warning-standin.png", "#search")
        # A subscription instead: the route Research gets and what it is billed to,
        # the same words on its card, in the control and on the providers card.
        page.click("#run-search-opt-claude-code")
        _settle(page, "claude-code")
        got = page.js(CONTROL % json.dumps("run-search"))
        card = page.js("return document.getElementById('agent-search-research').innerText")
        assert got["warning"] == "" and "Included in your Claude subscription usage." in got["now"]
        line = "Searches through " + CLAUDE_SEARCH + ". Included in your Claude subscription usage."
        assert line in card and line in page.js("return document.getElementById('run-ws-each').textContent")
        prov = {r["id"]: r for r in _api(world, "/api/providers")["providers"]}
        assert prov["claude-code"]["search"]["line"] == (
            "Web search: included in your Claude subscription usage. "
            "Not yet confirmed for this sign-in. " + routes.LIMIT_NOTES["claude-code"])
        assert prov["glm-coding"]["search"]["status"] == "disabled"
        _shot(page, "search-team-review-status-standin.png", "#search")
        _shot(page, "search-team-review-agent-card-standin.png", "#agent-research")
        # Changing the selection started no search and launched no runtime.
        assert world["searches"] == before == []
        assert page.errors == [], page.errors
    finally:
        page.quit()


# A task that needs search, with every subscription's search refused, says why beside a
# disabled Start; once Kimi Code's search works again nothing blocks Start.
@pytest.mark.usefixtures("web_search_on")
def test_a_plan_that_needs_search_says_why_before_start(world, tmp_path):
    from harness.research import refusals

    # Every subscription's search refused (one that can search would
    # serve Research under Automatic); Kimi Code's is checked again below.
    for c in ("chatgpt", "claude-code", "kimi-code"):
        refusals.record(c, "http 401 Unauthorized: not authorized")
    sid = _task(world, search_required=True)
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        got = page.js(CONTROL % json.dumps("run-search"))
        assert got["blocked"].startswith("This task needs web search, and Research has no search"), got
        # Said beside Start, before it is pressed.
        why = page.js("await until(() => document.getElementById('start-blocked')"
                      " && !document.getElementById('start-blocked').hidden, 30000);"
                      " return {disabled: document.getElementById('start').disabled,"
                      " text: document.getElementById('start-blocked').innerText}")
        assert why["disabled"] is True and why["text"].startswith("This task needs web search"), why
        # Kimi Code's search works again: Automatic gives Research its search,
        # and nothing blocks Start.
        refusals.clear("kimi-code")
        page.js("location.reload(); return 1")
        page.js(SETTLED, timeout=120)
        got = page.js(CONTROL % json.dumps("run-search"))
        assert got["blocked"] == "", got
        assert not page.js("return document.getElementById('start-blocked').innerText").startswith(
            "This plan needs web search")
        assert world["searches"] == []
    finally:
        page.quit()


# Each provider card states its route's search: included usage for Claude, disabled for
# the GLM Coding Plan, paid Kimi only in a run it is selected for.
def test_provider_cards_say_each_routes_search(world, tmp_path):
    page = _page(world, tmp_path, "/#settings/providers")
    try:
        lines = page.js("await until(() => document.querySelectorAll('[data-part=route-search]').length >= 5, 30000);"
                        " return Object.fromEntries([...document.querySelectorAll('[data-part=route-search]')]"
                        ".map(p => [p.id.slice(7), {text: p.innerText, status: p.dataset.status}]))")
        assert lines["claude-code"]["text"] == (
            "Web search: included in your Claude subscription usage. "
            "Not yet confirmed for this sign-in. " + routes.LIMIT_NOTES["claude-code"])
        assert lines["glm-coding"]["status"] == "disabled"
        assert "only in a run you select it for" in lines["kimi"]["text"]
        assert world["searches"] == []
    finally:
        page.quit()


# A card whose search was refused for its sign-in shows the provider's reason and a
# Check again button; showing sends nothing, and Check again (a stand-in that succeeds)
# is the one check sent and restores the card.
def test_a_refused_routes_card_says_why_and_check_again_is_the_one_search(world, tmp_path):
    from harness.research import refusals

    refusals.record("chatgpt", "http 401 Unauthorized: This ChatPass credential is not "
                               "authorized for the requested operation. (type "
                               "rejected_by_hardened_oauth_boundary)")
    checks: list = []

    # Stand-in for refusals.check_again: records the connection, clears its refusal and
    # reports a successful search.
    def check(conn, **kw):
        checks.append(conn)
        refusals.clear(conn)
        return {"ok": True, "outcome": "searched", "reason": "", "results": 1}

    world["monkeypatch"].setattr(refusals, "check_again", check)
    page = _page(world, tmp_path, "/#settings/providers")
    try:
        got = page.js("await until(() => document.getElementById('search-chatgpt'), 30000);"
                      " const p = document.getElementById('search-chatgpt');"
                      " return {text: p.innerText, status: p.dataset.status,"
                      " button: !!document.getElementById('search-check-chatgpt'),"
                      " others: [...document.querySelectorAll('[data-part=search-check]')].length}")
        assert got["status"] == "refused" and got["button"] and got["others"] == 1
        assert got["text"].startswith("Web search is not available: OpenAI refused search for "
                                      "this ChatGPT sign-in on Codex")
        assert "rejected_by_hardened_oauth_boundary" in got["text"]
        _shot(page, "search-refused-card-standin.png", "#search-chatgpt")
        assert checks == [] and world["searches"] == [], "showing it sends nothing"
        after = page.js("document.getElementById('search-check-chatgpt').click();"
                        " await until(() => !document.getElementById('search-check-chatgpt'), 30000);"
                        " return document.getElementById('search-chatgpt').innerText")
        assert checks == ["chatgpt"]
        assert after.startswith("Web search: included in your ChatGPT plan usage.")
        assert "search is available again" in after
        _shot(page, "search-refused-card-checked-standin.png", "#search-chatgpt")
    finally:
        page.quit()


# When Check again is refused again, the card keeps the provider's reason once and the
# status says only when it was checked.
def test_check_again_refused_again_says_when_and_never_repeats_the_reason(world, tmp_path):
    from harness.research import refusals

    why = ("http 401 Unauthorized: This ChatPass credential is not authorized for the "
           "requested operation. (type rejected_by_hardened_oauth_boundary)")
    refusals.record("chatgpt", why)

    # Stand-in for refusals.check_again: records the same refusal again and reports it.
    def check(conn, **kw):
        refusals.record(conn, why, source="check")
        return {"ok": False, "outcome": "refused", "reason": why}

    world["monkeypatch"].setattr(refusals, "check_again", check)
    page = _page(world, tmp_path, "/#settings/providers")
    try:
        page.js("await until(() => document.getElementById('search-check-chatgpt'), 30000); return 1")
        got = page.js("document.getElementById('search-check-chatgpt').click();"
                      " await until(() => /still refused/.test(document.getElementById('search-chatgpt').innerText), 30000);"
                      " return document.getElementById('search-chatgpt').innerText")
        assert got.count("rejected_by_hardened_oauth_boundary") == 1, got
        assert re.search(r"Checked at \S+.*: still refused\.", got), got
    finally:
        page.quit()


# Activity shows each recorded search with its query, route and result count, and a
# failed search with its reason.
def test_activity_shows_each_search_query_route_count_and_failure(world, tmp_path):
    from harness.record import events
    from tests.execution.test_request_bound import Run

    run = Run(Path(world["state"].runs_root), "run-search-page")
    run.audit.record(events.Plan(tickets=[{"id": "T-1", "problem": "p", "expected_files": [],
                                           "definition_of_done": "d"}], ticket_path="t.md"))
    run.audit.record(events.RoleStarted(stage="compare", role="rnd_compare", ticket_id="T-1"))
    start = next(e["ts"] for e in run.events() if e["event"] == "role_started")
    from datetime import datetime, timedelta

    at = datetime.fromisoformat(start)
    rows = [
        {"kind": "search", "agent": "rnd_compare", "at": (at + timedelta(milliseconds=100)).isoformat(),
         "query": "python csv library comparison 2026", "connection": "claude-code",
         "route": "claude-code-search", "via": "helper", "billing": "included", "result_count": 4,
         "results": [{"title": f"r{i}", "url": f"https://example.org/{i}"} for i in range(4)]},
        {"kind": "failure", "agent": "rnd_compare", "at": (at + timedelta(milliseconds=200)).isoformat(),
         "tool": "web_search", "target": "csv rfc 4180 errata", "reason": "the search timed out",
         "refused": False, "failure": "timeout", "connection": "claude-code"},
    ]
    (run.dir / "research.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    time.sleep(0.5)
    run.audit.record(events.RoleEnded(stage="compare", role="rnd_compare", outcome="ok", detail="",
                                      ticket_id="T-1"))
    page = _page(world, tmp_path, f"/#run/{run.run_id}")
    try:
        got = page.js("await until(() => document.querySelectorAll('[data-part=search-line]').length >= 2, 30000);"
                      " return [...document.querySelectorAll('[data-part=search-line]')].map(li =>"
                      " ({text: li.innerText, failed: li.dataset.failed}))")
        assert "Research searched “python csv library comparison 2026” through " + CLAUDE_SEARCH + ": 4 results." in got[0]["text"]
        assert got[1]["failed"] == "true" and "failed: the search timed out." in got[1]["text"]
        _shot(page, "search-activity-line-standin.png", "[data-part=search-line]")
        assert page.errors == [], page.errors
    finally:
        page.quit()
