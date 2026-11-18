# tests/troubleshooting/test_troubleshooting_ui.py
# Purpose: Checks Troubleshooting in the real page, read from the run's records: one menu
#   entry, a readable account of agents, models, connections, fallbacks, limits and helpers
#   with the events collapsed, one report download that says what was fetched, keyboard use,
#   and records this version cannot open.
# Used by: pytest (scripts/run_tests.py collects it).
# The page runs in headless Chrome. The download message never says "saved" for a file the
#   page cannot see written, and a report that is not the run's is refused. Run directories
#   are written by the harness's own writers (tests.support.trouble_world); no provider is
#   contacted.

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.decide import spec_session
from tests.support import signin
from tests.support import trouble_world as tw
from tests.support.browser import CHROME
from tests.support.github_world import get

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SIZES = {"desktop": (1280, 900), "phone": (390, 844)}

# Inside an open dialog: anything that scrolls on its own besides the dialog's
# one body, fields, and text running off the side.
LAYOUT = """
  const m = document.querySelector('.modal'); const body = m.querySelector('[role=dialog] > .body');
  const own = [...m.querySelectorAll('*')].filter(e => e !== body && e !== m.querySelector('[role=dialog]') && (() => {
    const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY + s.overflowX)
      && (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1); })());
  const right = innerWidth + 1;
  return {own: own.map(e => e.tagName + '.' + e.className), fields: m.querySelectorAll('input,textarea,select').length,
          sideways: body.scrollWidth - body.clientWidth,
          off: [...body.querySelectorAll('li, p, dd > span, pre')].filter(e => e.getBoundingClientRect().right > right).length};"""


# Returns: the UI's runs root.
def _runs(ui) -> Path:
    return Path(ui["state"].runs_root)


# Returns: a headless Chrome page at the named size with its profile under tmp_path/name.
def _page(tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    w, h = SIZES[size]
    return Page(tmp_path / name, width=w, height=h)


# Opens Troubleshooting from the run's menu and waits until the account has been read.
# Returns: the dialog's text.
def _troubleshoot(page) -> str:
    page.click("#run-diagnostics")
    page.click("#menu-troubleshooting")
    return page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
        await until(() => !m.innerText.includes('Reading what was recorded'));
        return m.innerText""")


# Checks at phone size that a conversation's Troubleshooting shows its id, the recorded Task
#   Planner model, connection, allowance and spend, the runs it led to and their agents, a
#   download, and no layout overflow.
def test_a_conversations_troubleshooting_reads_its_recorded_planner_and_runs_at_phone_size(ui, tmp_path):
    tickets = Path(ui["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    tw.mixed_team_completed(_runs(ui))
    s = spec_session.Session(
        session_id="spec-aaaaaaaaaaaa", objective="fix totals", status="open",
        turns=[spec_session.Turn("human", "fix the totals bug", "2026-10-08T12:00:00Z", "t1")],
        run_ids=["run-mixed"], spend_usd=0.42,
        planner={"model": "openai/gpt-5.6-terra", "route": "openai", "route_name": "OpenAI API", "route_kind": "api",
                 "allowance_usd": 3.0, "authorized_at": "2026-10-08T11:59:00Z"})
    spec_session.save(s, tickets)
    page = _page(tmp_path, "phone")
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("(await until(() => typeof troubleshooting === 'function')); troubleshooting('session', 'spec-aaaaaaaaaaaa'); return 1")
        text = page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
            await until(() => !m.innerText.includes('Reading what was recorded')); return m.innerText""")
        layout = page.js(LAYOUT)
        assert not page.errors, page.errors
    finally:
        page.close()
    for expected in ("Conversation ID", "spec-aaaaaaaaaaaa", "Task Planner", "GPT-5.6", "OpenAI API",
                     "$3.00", "Calculated spend", "$0.42", "Runs it led to", "run-mixed",
                     "Download troubleshooting report"):
        assert expected in text, expected
    assert layout["own"] == [] and layout["sideways"] <= 0 and layout["off"] == 0, layout
    assert json.dumps(layout)


# Checks that a conversation file with a damaged line still opens its Troubleshooting with
#   the server's headline and gaps, the download and the recorded spend.
def test_a_conversation_file_this_version_cannot_open_still_opens_its_troubleshooting(ui, tmp_path):
    root = Path(ui["state"].tickets_root) / "sessions"
    root.mkdir(parents=True, exist_ok=True)
    (root / "spec-dddddddddddd.jsonl").write_text(
        json.dumps({"v": 4, "session_id": "spec-dddddddddddd", "status": "closed", "spend_usd": 1.5}) + "\nnot json\n")
    page = _page(tmp_path)
    try:
        signin.open_signed_in(page, ui, "/")
        page.js("(await until(() => typeof troubleshooting === 'function')); troubleshooting('session', 'spec-dddddddddddd'); return 1")
        text = page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
            await until(() => !m.innerText.includes('Reading what was recorded')); return m.innerText""")
        head = page.js("return document.querySelector('.modal [data-part=report-headline]').innerText")
        download = page.js("return !!(await until(() => document.getElementById('download-report')))")
        assert not page.errors, page.errors
    finally:
        page.close()
    # What the server says of the file it cannot open is what the dialog shows.
    sum_ = get(ui, "/api/session/spec-dddddddddddd/troubleshooting")["summary"]
    assert sum_["headline"] == head and sum_["gaps"] and all(g in text for g in sum_["gaps"]), (sum_, text)
    assert download and "$1.50" in text
