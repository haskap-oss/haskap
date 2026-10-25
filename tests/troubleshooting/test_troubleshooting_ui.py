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
import re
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


# Opens the signed-in page at the run's page and waits for its menu button.
def _open_run(page, ui, run_id):
    signin.open_signed_in(page, ui, f"/#run/{run_id}")
    page.js("(await until(() => document.getElementById('run-diagnostics'))); return 1")


# Opens Troubleshooting from the run's menu and waits until the account has been read.
# Returns: the dialog's text.
def _troubleshoot(page) -> str:
    page.click("#run-diagnostics")
    page.click("#menu-troubleshooting")
    return page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
        await until(() => !m.innerText.includes('Reading what was recorded'));
        return m.innerText""")


# Checks that the run menu has only Project details and Troubleshooting, that the dialog has
#   one download and no separate audit records entry, keeps the events collapsed until
#   opened, names the agents, models, connections, fallbacks and limits in words, and has no
#   inner scrolling, fields or text running off the side.
@pytest.mark.parametrize("size", ["desktop"])
def test_one_troubleshooting_entry_reads_what_happened_and_keeps_the_events_collapsed(ui, tmp_path, size):
    tw.chain_fallback(_runs(ui))
    page = _page(tmp_path, size)
    try:
        _open_run(page, ui, "run-chain")
        page.click("#run-diagnostics")
        menu = page.js("return [...(await until(() => document.querySelector('[role=menu]'))).querySelectorAll('[role=menuitem]')]"
                       ".map(b => b.textContent)")
        page.click("#menu-troubleshooting")
        text = page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
            await until(() => !m.innerText.includes('Reading what was recorded'));
            return m.innerText""")
        state = page.js("""const m = document.querySelector('.modal');
            const ev = m.querySelector('#dx-events');
            return {open: ev.open, records: m.querySelectorAll('pre.record').length,
                    audit: [...m.querySelectorAll('button, summary')].filter(b => /audit records/i.test(b.textContent)).length,
                    downloads: [...m.querySelectorAll('button')].filter(b => /Download troubleshooting report/.test(b.textContent)).length,
                    first: m.querySelector('[role=dialog] > .body dd > span').innerText}""")
        layout = page.js(LAYOUT)
        page.click("#dx-events > summary")
        opened = page.js("""const m = document.querySelector('.modal');
            const pre = await until(() => m.querySelector('#dx-events pre.record'));
            return pre.innerText""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert menu == ["Project details", "Troubleshooting"], menu
    assert state["audit"] == 0 and state["downloads"] == 1, "one entry, one download"
    assert state["open"] is False and state["records"] == 0, "no wall of records until asked"
    assert state["first"] == "run-chain"
    # The account of what happened: who, on what, why, in words.
    for expected in ("Agents, models and connections", "Fallbacks and limits", "What actually ran",
                     "GLM-5.3 (Coding Plan) on GLM Coding Plan", "GLM-5.3 on GLM API",
                     "Moved to the next connection", "Builder", "Why: the usage limit was reached",
                     "Admitted within the API spending limit set at Start",
                     "Checked: the model can do this agent's work (passed)",
                     "No picture is recorded", "No helper was asked for", "What this report cannot show"):
        assert expected in text, expected
    assert "chain_transition" in opened and "run-chain" in opened
    assert layout["own"] == [] and layout["fields"] == 0 and layout["sideways"] <= 0 and layout["off"] == 0, layout


# Checks that a run paused at a usage limit names the agent, connection, the limit, the next
#   step, the reset, the billing move and the verified pause checkpoint.
def test_a_run_paused_at_a_limit_says_what_stopped_where_and_what_can_be_done(ui, tmp_path):
    tw.plan_limit_pause(_runs(ui))
    page = _page(tmp_path)
    try:
        _open_run(page, ui, "run-limit")
        text = _troubleshoot(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    for expected in ("Paused at a usage limit", "Builder", "GLM-5.3 (Coding Plan) on GLM Coding Plan",
                     "the usage limit was reached", "Next step", "Resets", "Switched how this agent is billed",
                     "Moved from the plan to paused", "no allowance was approved",
                     "1 pause checkpoint(s) match the digest recorded when they were written"):
        assert expected in text, expected


# Checks that an exhausted chain leads with the chain_exhausted problem for the Builder and
#   says why each entry could not take the work and that the run paused with its work saved.
def test_an_exhausted_chain_lists_each_entry_and_why_it_could_not_take_the_work(ui, tmp_path):
    tw.chain_exhausted(_runs(ui))
    page = _page(tmp_path)
    try:
        _open_run(page, ui, "run-exhausted")
        text = _troubleshoot(page)
    finally:
        page.close()
    # The dialog leads with the record's own problem: the exhausted chain, the agent by its name.
    [top] = get(ui, "/api/run/run-exhausted/troubleshooting")["summary"]["what_failed"]
    assert top["kind"] == "chain_exhausted" and top["agent_name"] == "Builder", top
    assert (top.get("title") or top["label"]) in text, top
    assert "GLM-5.3 (Coding Plan) on GLM Coding Plan: GLM Coding Plan usage limit" in text
    assert "GLM-5.3 on GLM API: not tried. No API allowance was approved for this run." in text
    assert "the run paused with its work saved" in text


# Checks that nested helpers are counted with their depth and families, and that each shows
#   who asked for it, what it ran on and how it ended.
def test_nested_helpers_show_who_asked_and_what_each_ran_on(ui, tmp_path):
    tw.nested_delegation(_runs(ui))
    page = _page(tmp_path)
    try:
        _open_run(page, ui, "run-nested")
        text = _troubleshoot(page)
    finally:
        page.close()
    d = get(ui, "/api/run/run-nested/troubleshooting")["summary"]["delegation"]
    assert d["count"] == 3 and d["deepest"] == 2 and d["family_names"] == ["Anthropic", "OpenAI", "Z.ai (GLM)"], d
    assert "3 helpers" in text and all(name in text for name in d["family_names"])
    for expected in ("Helper 1", "asked by Builder", "GPT-5.6", "OpenAI API", "GLM-5.3 (Coding Plan) on GLM Coding Plan",
                     "Helper 2.1", "Claude Sonnet 5 on Anthropic API", "failed", "its work was taken in"):
        assert expected in text, expected


# Checks that a damaged record reads as unreadable on the run page and that its
#   Troubleshooting says why.
def test_a_record_this_version_cannot_open_still_has_its_troubleshooting(ui, tmp_path):
    tw.damaged(_runs(ui))
    page = _page(tmp_path)
    try:
        for run, expected in (("run-damaged", ("damaged line", "skipped", "can be read, but not approved")),):
            signin.open_signed_in(page, ui, f"/#run/{run}")
            shown = page.js("""const s = await until(() => document.querySelector('[data-part=run-summary]'));
                await until(() => document.getElementById('run-diagnostics'));
                return s.dataset.state""")
            assert shown == "unreadable", "a record that cannot be opened, not a run that did not start"
            text = _troubleshoot(page)
            for e in expected:
                assert e in text, (run, e)
            page.js("document.querySelector('.modal [data-part=dialog-actions] button').click(); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# Checks that the download says the report was sent to the browser with its name and size
#   (never "Saved"), that a report of another run or a 404 answer is not handed over and
#   says why.
def test_the_download_says_what_it_fetched_and_refuses_another_runs_report(ui, tmp_path):
    tw.chain_fallback(_runs(ui))
    page = _page(tmp_path)
    try:
        _open_run(page, ui, "run-chain")
        page.click("#run-diagnostics")
        page.click("#menu-troubleshooting")
        page.js("await until(() => document.getElementById('download-report')); return 1")
        # The page cannot see the browser write a file: stub the click so the
        # test (and a real person's Downloads folder) is left alone, and read
        # what the page said about it.
        page.js("""window.__saved = []; HTMLAnchorElement.prototype.click = function(){
            window.__saved.push({name: this.download, href: this.href.slice(0, 5)}); }; return 1""")
        page.click("#download-report")
        said = page.js("""const m = document.querySelector('.modal');
            await until(() => /^Sent|^Nothing/.test(m.querySelector('.pmsg').textContent));
            return {msg: m.querySelector('.pmsg').textContent, saved: window.__saved,
                    button: document.getElementById('download-report').disabled}""")
        # A server that answers with some other run's report.
        page.js("""const real = window.fetch; window.fetch = async (u, o) => {
            if (String(u).endsWith('/report')) {
              const r = await real(u, o); const rep = JSON.parse(await r.text()); rep.run_id = 'run-other';
              return new Response(JSON.stringify(rep), {status: 200, headers: {'Content-Type': 'application/json'}}); }
            return real(u, o); }; return 1""")
        page.click("#download-report")
        refused = page.js("""const m = document.querySelector('.modal');
            await until(() => /^Nothing/.test(m.querySelector('.pmsg').textContent));
            return {msg: m.querySelector('.pmsg').textContent, saved: window.__saved.length}""")
        gone = page.js("""window.fetch = async () => new Response(JSON.stringify({error: 'no such run: run-chain'}), {status: 404});
            document.getElementById('download-report').click();
            const m = document.querySelector('.modal'); await until(() => /^Nothing[^]*no such run/.test(m.querySelector('.pmsg').textContent));
            return m.querySelector('.pmsg').textContent""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert said["msg"].startswith("Sent to your browser as haskap-run-run-chain-report.json (")
    assert re.search(r"\(\d[\d,]* KB\)", said["msg"]) and "Saved" not in said["msg"], said["msg"]
    assert said["saved"] == [{"name": "haskap-run-run-chain-report.json", "href": "blob:"}] and said["button"] is False
    assert refused["msg"].startswith("Nothing was saved: the server sent the report of another run (run-other)")
    assert refused["saved"] == 1, "a report that is not this run's is never handed over"
    assert gone.startswith("Nothing was saved: no such run: run-chain")


# Checks that the menu opens with Enter, Troubleshooting is reached with ArrowDown and
#   Enter, the events open with Enter on their summary, and Escape closes the dialog.
def test_the_entry_is_reachable_and_closes_from_the_keyboard(ui, tmp_path):
    tw.chain_fallback(_runs(ui))
    page = _page(tmp_path)
    try:
        _open_run(page, ui, "run-chain")
        page.js("document.getElementById('run-diagnostics').focus(); return 1")
        page.press("Enter")
        # The menu puts focus on its first item; down to Troubleshooting, then Enter.
        page.js("(await until(() => document.activeElement.id === 'menu-project')); return 1")
        page.press("ArrowDown")
        focused = page.js("return document.activeElement.id")
        page.press("Enter")
        page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
            await until(() => !m.innerText.includes('Reading what was recorded')); return 1""")
        # The events are a native disclosure: Enter on its summary opens it.
        page.js("document.querySelector('#dx-events > summary').focus(); return 1")
        page.press("Enter")
        events = page.js("""return (await until(() => document.querySelector('#dx-events pre.record'))).innerText.length > 0""")
        page.call("Input.dispatchKeyEvent", type="keyDown", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        page.call("Input.dispatchKeyEvent", type="keyUp", key="Escape", code="Escape", windowsVirtualKeyCode=27)
        closed = page.js("""return await until(() => !document.querySelector('.modal'), 5000).then(() => true, () => false)""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert focused == "menu-troubleshooting"
    assert events is True and closed is True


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
                     "Claude Sonnet 5 on Claude subscription", "on OpenAI API",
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
