# tests/ui/test_spending_limit_setup_ui.py
# Purpose: Checks the setup page's API spending limit through the real page, in a real
#   Chrome, with a leftover run-defaults.json in the settings folder.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A team on subscriptions alone gets no spending section at all. A run edit that adds a
# paid route brings the limit in unset, with Start waiting for it and no amount offered
# from the leftover file; a limit the person set is kept.
# Nothing leaves this computer: the server is in this process on the stand-ins.

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.ui.test_leftover_run_defaults import API_TEAM, put_leftover, snapshot

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
INSTALLED = {"version": "2.1.285", "home": "/nonexistent", "binary": "/nonexistent/claude"}
TICKET = ("# T-1: total_pages drops the final partial page.\n\n"
          "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
          "## Problem\n\nsrc/paginate.py:total_pages floors where it must round up.\n\n"
          "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
          "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
          "## Notes\n\n(none)\n")


# The journey's UI with no agent profile saved, Claude Code reported as installed and a
# Claude subscription recorded as connected.
# Returns: the journey dict.
@pytest.fixture
def world(journey, monkeypatch):
    from harness.subscription import claude_code, claude_signin

    for d in ap.PROFILES:
        ap.clear(d.id)
    monkeypatch.setattr(claude_code, "installed", lambda: INSTALLED)
    claude_signin._save_account({"version": 1, "state": "connected", "auth_method": "claude.ai",
                                 "email": "owner@example.org", "org": "0123456789abcdef",
                                 "subscription": "max", "connected_at": time.time() - 60,
                                 "verified": {}, "limit": None, "cli_version": "2.1.285",
                                 "checked_at": time.time()})
    return journey


# Sends a signed-in JSON request to the UI server.
# Returns: (HTTP status, parsed JSON body).
# Errors: urllib.error.HTTPError on an error status.
def _api(w, method, path, body=None):
    req = urllib.request.Request(w["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("X-Haskap-Session", w["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read())


# Opens a signed-in Chrome page at the given window size on `path`.
# Returns: the Page; the caller closes it.
def _open(w, tmp_path, size, path, name="chrome"):
    from tests.support.browser import Page

    width, height = SIZES[size]
    page = Page(tmp_path / name, width=width, height=height)
    signin.open_signed_in(page, w, path)
    return page


# Writes the ticket and a ready spec session with an empty recommendation pointing to
# it.
# Returns: the session id.
def _task(w):
    tickets = Path(w["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    (tickets / "0001-T-1.md").write_text(TICKET)
    s = spec_session.Session(session_id=spec_session.new_session_id(), objective="fix totals", status="ready",
                             recommendation={})
    s.ticket_path = str(tickets / "0001-T-1.md")
    spec_session.save(s, tickets)
    return s.session_id


# Waits until the team tree is drawn and not stale and the routing section exists.
def _settled(page):
    page.js("await until(() => document.querySelector('ul.agent-tree') && !document.querySelector('ul.agent-tree.stale')"
            " && document.getElementById('routing')); return 1", timeout=90)


# Waits for `selector`, scrolls it to the centre and clicks it.
def _click(page, selector):
    page.js(f"const e = await until(() => document.querySelector({json.dumps(selector)}));"
            " e.scrollIntoView({block: 'center'}); e.click(); return 1")


# A subscription-only team has no spending section; a run edit adding an API backup
# brings the limit in unset with no amount offered from the leftover run-defaults.json, a
# limit the person set survives removing and re-adding the backup, and neither the
# builder's saved profile nor the leftover file is changed.
def test_the_limit_appears_only_when_an_edit_gives_the_team_a_paid_route_and_a_set_one_is_kept(
        world, tmp_path):
    leftover = put_leftover()
    before = snapshot(leftover)
    _api(world, "POST", "/api/providers/glm-coding/key", {"key": "a1b2c3d4e5f60718293a4b5c6d7e8f90.CodingPlanKey0001"})
    claude = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
    plan = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
    for pid in API_TEAM:
        ap.save(pid, plan if pid.startswith("reviewer-") else claude, [])
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", f"/#setup/{sid}")
    option = '#pick-builder-a-1-list [role=option][data-key="anthropic::anthropic/claude-opus-5"]'
    try:
        _settled(page)
        none = page.js("return {field: !!document.getElementById('wf-allowance'),"
                       " hidden: document.getElementById('routing').hidden,"
                       " text: document.getElementById('routing').innerText}")
        assert none == {"field": False, "hidden": True, "text": ""}, none
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _click(page, "#pick-builder-a-add")
        page.js("await until(() => document.getElementById('pick-builder-a-1-list')); return 1")
        page.js(f"await until(() => document.querySelector('{option}')); document.querySelector('{option}').click(); return 1")
        page.js("await until(() => document.getElementById('wf-allowance'), 30000); return 1", timeout=60)
        got = page.js("""return {amount: document.getElementById('wf-allowance').value,
            start: document.getElementById('start').disabled,
            offer: !!document.getElementById('use-default-limit')}""")
        assert got == {"amount": "", "start": True, "offer": False}, got
        # Set, then the paid backup removed and added again: the limit stays the person's.
        page.js("""const i = document.getElementById('wf-allowance'); i.value = '9';
                   i.dispatchEvent(new Event('change', {bubbles: true})); return 1""")
        page.js("await until(() => !document.getElementById('start-blocked').innerText.includes('Set the API spending limit')); return 1")
        _click(page, "#pick-builder-a-1-remove")
        page.js("await until(() => document.getElementById('routing').hidden, 30000); return 1", timeout=60)
        _click(page, "#pick-builder-a-add")
        page.js("await until(() => document.getElementById('pick-builder-a-1-list')); return 1")
        page.js(f"await until(() => document.querySelector('{option}')); document.querySelector('{option}').click(); return 1")
        page.js("await until(() => document.getElementById('wf-allowance'), 30000); return 1", timeout=60)
        assert page.js("return document.getElementById('wf-allowance').value") == "9"
        assert page.js("return !document.getElementById('start-blocked').innerText.includes('Set the API spending limit')")
        assert not page.errors, page.errors
    finally:
        page.close()
    # The profile was not written by the edit, nor the leftover file by anything.
    assert ap.get("builder").chain() == [claude]
    assert snapshot(leftover) == before


# The limit as typed is the limit Start sends: typing an amount (no blur, no Enter) lets a single
# press of Start send it, and an amount typed over a set one is the one sent, not the earlier one.
# The page's POST /api/run is held in the page (recorded, answered with a refusal): no run starts.
def test_start_sends_the_limit_as_typed_with_one_press(world, tmp_path):
    put_leftover()
    _api(world, "POST", "/api/providers/glm-coding/key", {"key": "a1b2c3d4e5f60718293a4b5c6d7e8f90.CodingPlanKey0001"})
    claude = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
    plan = {"route": "glm-coding", "model": "glm-coding/glm-5.3"}
    for pid in API_TEAM:
        ap.save(pid, plan if pid.startswith("reviewer-") else claude, [])
    sid = _task(world)
    page = _open(world, tmp_path, "desktop", f"/#setup/{sid}")
    option = '#pick-builder-a-1-list [role=option][data-key="anthropic::anthropic/claude-opus-5"]'
    try:
        _settled(page)
        _click(page, "#edit-builder-a")
        page.js("await until(() => document.getElementById('pick-builder-a-0')); return 1")
        _click(page, "#pick-builder-a-add")
        page.js(f"await until(() => document.querySelector('{option}')); document.querySelector('{option}').click(); return 1")
        page.js("await until(() => document.getElementById('wf-allowance'), 30000); return 1", timeout=60)
        page.js("""window.__runs = []; const real = window.fetch;
          window.fetch = (u, o) => { if (String(u).endsWith('/api/run') && o && o.method === 'POST') {
            __runs.push(JSON.parse(o.body));
            return Promise.resolve(new Response(JSON.stringify({error: 'Held by the test.', kind: 'held'}),
              {status: 200, headers: {'Content-Type': 'application/json'}})); }
            return real(u, o); }; return 1""")
        sent = "return __runs.map(b => (b.workflow.parameters || {}).run_usd)"
        page.click("#wf-allowance")
        page.type("5")
        page.click("#start")
        page.js("await until(() => __runs.length); return 1")
        assert page.js(sent) == [5], page.js("return __runs")
        page.js("await until(() => document.getElementById('start').textContent === 'Start run'); return 1")
        page.click("#wf-allowance")
        page.js("const i = document.getElementById('wf-allowance'); i.select(); return 1")
        page.type("7")
        page.click("#start")
        page.js("await until(() => __runs.length === 2); return 1")
        assert page.js(sent) == [5, 7]
        assert page.js("return document.getElementById('wf-allowance').value") == "7"
        assert not page.errors, page.errors
    finally:
        page.close()
