# tests/ui/test_usability_pass.py
# Purpose: Checks everyday UI surfaces in Chrome on the stand-ins, with real clicks and
#   keys.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Help sits beside Settings; the home screen shows no clone path and no draft-PR
# promise; billing is said directly (and simulated in the demo); the short conversation
# and run menus' Project details name the project folder on the execution computer (also
# through an SSH tunnel); Task settings are read only; Troubleshooting reads without
# slit-sized scrolling boxes and downloads a redacted report.
# Pages are at the default 1280x900, or the desktop size (SIZES) where a test is
# parametrized. Needs a sandbox and Landlock ABI 6.

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import signin
from tests.ui.test_settings_ui import TICKET

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SIZES = {"desktop": (1280, 900)}

# Inside an open dialog: anything that scrolls on its own besides the dialog
# body, read-only values shown in form fields, and text cut off sideways.
SCROLLERS = """
  const m = document.querySelector('.modal'); const body = m.querySelector('[role=dialog] > [data-part=dialog-body]');
  const own = [...m.querySelectorAll('*')].filter(e => e !== body && e !== m.querySelector('[role=dialog]') && (() => {
    const s = getComputedStyle(e); return /(auto|scroll)/.test(s.overflowY + s.overflowX)
      && (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1); })());
  return {own: own.map(e => e.tagName + '.' + e.className),
          fields: m.querySelectorAll('input,textarea,select').length,
          cut: [...m.querySelectorAll('dd, pre.record')].filter(e => e.scrollWidth > e.clientWidth + 1).length,
          slits: [...m.querySelectorAll('pre, dd')].filter(e => e.getBoundingClientRect().height < 14).length};"""


# Opens a Chrome page signed in with GitHub connected and the repository chosen
# (everything before the first message).
# Returns: the Page; the caller closes it.
def _page(journey, tmp_path, name="chrome"):
    from tests.support.browser import Page
    from tests.ui.test_ui_conversation import _signed_in

    page = Page(tmp_path / name)
    _signed_in(page, journey)
    return page


LONG = "/home/owner/" + "a-rather-deep-folder/" * 24 + "acme-widgets"


# Saves a ready planner conversation with the settings test's ticket and the project
# folder `repo_path` (by default a very long path).
# Returns: the conversation's session id.
def _task(journey, repo_path: str = LONG) -> str:
    tickets = Path(journey["state"].tickets_root)
    tickets.mkdir(parents=True, exist_ok=True)
    sid = spec_session.new_session_id()
    path = tickets / f"0001-{sid[-6:]}.md"
    path.write_text(TICKET)
    spec_session.save(spec_session.Session(session_id=sid, objective="fix totals", status="ready",
                                           ticket_path=str(path), repo_path=repo_path),
                      tickets)
    return sid


# Help is a visible button of at least 36x36 px just left of Settings, outside the page
# list, and Enter on it opens Help as the current page without sideways scroll.
@pytest.mark.parametrize("size", ["desktop"])
def test_help_sits_beside_settings_and_opens_by_keyboard(journey, tmp_path, size):
    page = _page(journey, tmp_path)
    try:
        page.size(*SIZES[size])
        if not page.js("return !!document.getElementById('nav-help').offsetParent"):
            page.click("#menu")
            page.js("await until(() => document.querySelector('#menu[aria-expanded=true]')); return 1")
        foot = page.js("""const h = document.getElementById('nav-help'), s = document.getElementById('nav-settings');
            const a = h.getBoundingClientRect(), b = s.getBoundingClientRect();
            return {name: h.textContent.trim(), title: h.title, visible: !!h.offsetParent,
                    beside: Math.abs(a.top - b.top) < 2 && a.right <= b.left + 1 && b.left - a.right < 12,
                    size: [Math.round(a.width), Math.round(a.height)],
                    inPages: !!document.querySelector('[data-part=main-nav] #nav-help')}""")
        page.js("document.getElementById('nav-help').focus(); return 1")
        page.press("Enter")
        opened = page.js("await until(() => location.hash === '#help' && document.getElementById('help-heading'));"
                         " return {current: document.getElementById('nav-help').getAttribute('aria-current'),"
                         " wide: document.documentElement.scrollWidth}")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert foot["name"] == "Help" and foot["title"] == "Help" and foot["visible"], foot
    assert foot["beside"] and not foot["inPages"], foot
    assert foot["size"][0] >= 36 and foot["size"][1] >= 36, "a usable click target"
    assert opened["current"] == "page" and opened["wide"] <= SIZES[size][0], opened


# The home screen's steps are centred under the heading, name the repository and the
# account but not the project folder or a draft pull request, and mark describing the
# task as the current step.
def test_the_home_screen_shows_the_project_not_its_folder_and_promises_no_draft_pr(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        folder = page.js("return meta.repo_path")
        home = page.js("""const S = k => document.querySelector('[data-part=first-run-step][data-key="' + k + '"]');
            await until(() => S(2) && S(2).dataset.state === 'done');
            const e = document.querySelector('[data-part=welcome]');
            return {text: e.innerText, details: e.querySelectorAll('details').length,
                    project: S(2).innerText, account: S(1).innerText, now: S(3).dataset.state,
                    // Centre of the steps against the heading's: the column is centred.
                    off: (r => r.left + r.width / 2)(e.querySelector('[data-part=first-run-steps]').getBoundingClientRect())
                       - (r => r.left + r.width / 2)(e.querySelector('h2').getBoundingClientRect())}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert abs(home["off"]) < 2, f"the steps are {home['off']}px off centre"
    assert len(folder) > 3 and folder not in home["text"], folder
    assert "local path" not in home["text"].lower() and home["details"] == 0
    assert "draft pull request" not in home["text"] and "draft PR" not in home["text"]
    assert "acme/widgets · main" in home["project"] and "@octo" in home["account"]
    assert home["now"] == "current", "the next step, describing the task, is the one marked"


# A conversation's menu offers Project details and Troubleshooting first (then managing the
# conversation, with Delete last); Project details names the folder on the execution computer with a copy button, wraps the long path
# with no inner scroller, and reads the same through a stand-in SSH tunnel.
def test_project_details_name_the_folder_on_the_execution_computer_also_through_a_tunnel(journey, tmp_path):
    from tests.support.signin import Tunnel

    sid = _task(journey)
    folder = LONG
    tunnel = Tunnel(journey["state"].port)
    seen = {}
    try:
        for how, base in (("direct", journey), ("tunnel", tunnel.base)):
            from tests.support.browser import Page

            page = Page(tmp_path / how)
            try:
                signin.open_signed_in(page, base, f"/#session/{sid}", session=journey["session"])
                page.click("#conv-details")
                menu = page.js("return [...(await until(() => document.querySelector('[role=menu]')))"
                               ".querySelectorAll('button')].map(b => b.textContent)")
                page.js("await until(() => document.activeElement && document.activeElement.id === 'menu-project');"
                        " return 1")
                page.press("Enter")                     # the first item has focus: Project details
                details = page.js("""const m = await until(() => document.querySelector('.modal'));
                    const dl = m.querySelector('dl.facts-ro');
                    return {title: m.querySelector('h3').innerText,
                            facts: Object.fromEntries([...dl.querySelectorAll('dt')].map(dt =>
                              [dt.innerText, dt.nextElementSibling.querySelector('[data-part=fact-value]').innerText])),
                            copy: [...dl.querySelectorAll('dd button')].map(b => b.getAttribute('aria-label'))}""")
                details["scrollers"] = page.js(SCROLLERS)
                seen[how] = {"menu": menu, **details}
                assert not page.errors, page.errors
            finally:
                page.close()
    finally:
        tunnel.close()
    host = next(k for k in seen["direct"]["facts"] if k.startswith("Project folder on ")).removeprefix("Project folder on ")
    for how, s in seen.items():
        assert s["menu"][:2] == ["Project details", "Troubleshooting"], (how, s["menu"])
        assert s["menu"][-1] == "Delete conversation", (how, s["menu"])
        assert s["title"] == "Project details"
        assert s["facts"]["Project folder on " + host] == folder, (how, s["facts"])
        assert s["facts"]["Execution computer"] == host and s["facts"]["Repository"]
        assert "Copy project folder on " + host.lower() in s["copy"], s["copy"]
        assert not any(k.startswith("This run") for k in s["facts"]), "a conversation has no run working copy"
        assert s["scrollers"]["own"] == [] and s["scrollers"]["fields"] == 0, s["scrollers"]
        assert s["scrollers"]["cut"] == 0, "the long folder wraps instead of running off the side"
    assert seen["tunnel"]["facts"] == seen["direct"]["facts"], "the tunnel changes nothing about where the work is"
    assert tunnel.carried > 0, "the second browser really came through the tunnel"


# The planner line says the route billed and the conversation's API spending limit
# directly; in the demo it says it is simulated and nothing is billed.
def test_billing_is_said_directly_and_the_demo_says_it_is_simulated(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        real = page.js("return (await until(() => document.getElementById('planner-line').textContent)).trim()")
        page.close()
        journey["state"].demo = "SIMULATED DEMO for this test"
        from tests.support.browser import Page

        page = Page(tmp_path / "demo")
        signin.open_signed_in(page, journey)
        demo = page.js("return (await until(() => document.getElementById('planner-line').textContent)).trim()")
        assert not page.errors, page.errors
    finally:
        page.close()
        journey["state"].demo = ""
    assert real.startswith("Haskap runs on ") and ". Billed through " in real and " API. " in real, real
    assert "API spending limit for this conversation: $" in real and "may spend" not in real, real
    # The billing sentence says it is simulated; the Task Planner's line may follow it.
    assert "Simulated: nothing is billed." in demo and "Billed through" not in demo, demo


# The ui fixture with a default workflow saved for its run, whose reviewer verdicts
# carry a very long path and a planted API key in their reasoning.
# Returns: the ui fixture's dict.
@pytest.fixture
def run_ui(ui):
    from harness.workflow import definition as wf
    from tests.ui.test_workflow_ui import CONFIG

    run = ui["world"]["run_dir"]
    wf.save(run, wf.default_definition(ui["config"], CONFIG))
    # A long path and a planted key in a reviewer's recorded reasoning: the
    # viewer must wrap the one and the report must not carry the other.
    log = run / "audit.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    for r in rows:
        if r.get("event") == "verdict":
            r["reasoning"] = ("Checked /" + "very-long-folder-name/" * 40 + " and found a leaked key sk-ant-api03-"
                              + "A" * 48 + ".")
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return ui


# The run menu offers Project details, Task settings and Troubleshooting; Task settings
# are read only and show the recorded workflow; Troubleshooting opens on a summary with
# raw events collapsed, no inner scrollers or slits, and one download whose report
# redacts the planted key and holds no session.
@pytest.mark.parametrize("size", ["desktop"])
def test_run_menu_task_settings_and_a_readable_troubleshooting_with_a_redacted_report(run_ui, tmp_path, size):
    from tests.support.browser import Page

    ui = run_ui
    page = Page(tmp_path / "chrome")
    try:
        page.size(*SIZES[size])
        signin.open_signed_in(page, ui, "/#run/run-1")
        page.click("#run-diagnostics")
        menu = page.js("return [...(await until(() => document.querySelector('[role=menu]')))"
                       ".querySelectorAll('button')].map(b => b.textContent)")
        page.click("#menu-task-settings")
        settings = page.js("""const m = await until(() => document.querySelector('.modal dl.facts-ro') && document.querySelector('.modal'));
            const lv = await api('/api/run/run-1/live'), wf = (lv.context || {}).workflow || {};
            const recorded = ((wf.stack || {}).components || []).map(c => c.name).join(', ');
            const shown = [...m.querySelectorAll('dt')].find(dt => dt.innerText === 'Workflow');
            return {text: m.innerText, controls: m.querySelectorAll('input,select,textarea').length,
                    workflow: shown ? shown.nextElementSibling.innerText : '', recorded,
                    buttons: [...m.querySelectorAll('button')].map(b => b.textContent)}""")
        page.js("document.querySelector('.modal [data-part=dialog-actions] button').click(); return 1")
        page.click("#run-diagnostics")
        page.click("#menu-troubleshooting")
        # One entry: a readable summary first, the events behind it collapsed
        # until asked for. There is no second "audit records" control.
        shown = page.js("""const m = await until(() => document.querySelector('.modal [data-part=report-headline]') && document.querySelector('.modal'));
            const ev = m.querySelector('#dx-events');
            return {text: m.innerText.slice(0, 4000), id: m.querySelector('[data-part=fact-value]').innerText,
                    eventsOpen: ev.open, preBefore: m.querySelectorAll('pre.record').length,
                    audit: [...m.querySelectorAll('button')].filter(b => /audit records/i.test(b.textContent)).length,
                    download: [...m.querySelectorAll('button')].filter(b => /Download troubleshooting report/.test(b.textContent)).length}""")
        page.click("#dx-events > summary")
        opened = page.js("""const m = document.querySelector('.modal');
            const pre = await until(() => m.querySelector('#dx-events pre.record'));
            return {len: pre.innerText.length, hasVerdict: pre.innerText.includes('verdict')}""")
        scroll = page.js(SCROLLERS)
        got = page.js("""const r = await fetch('/api/run/run-1/report', {headers: {'X-Haskap-Session': SESSION}});
            return {status: r.status, kind: r.headers.get('Content-Disposition'), body: await r.text()}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert menu == ["Project details", "Task settings", "Troubleshooting"], menu
    # What the run recorded when it started, not what is configured now.
    assert settings["workflow"] and settings["workflow"] == settings["recorded"], settings
    assert settings["controls"] == 0, settings
    assert settings["buttons"] == ["Close"], "nothing to change on a run that has started"
    for k in ("Workflow", "Builder", "When an agent’s routes are used up", "API spending limit"):
        assert k in settings["text"], k
    assert shown["id"] == "run-1"
    assert shown["audit"] == 0 and shown["download"] == 1, shown
    assert shown["eventsOpen"] is False and shown["preBefore"] == 0, "no wall of raw records by default"
    assert opened["len"] > 0 and opened["hasVerdict"], opened
    assert scroll["own"] == [] and scroll["fields"] == 0 and scroll["cut"] == 0 and scroll["slits"] == 0, scroll
    assert got["status"] == 200 and got["kind"] == 'attachment; filename="haskap-run-run-1-report.json"'
    report = json.loads(got["body"])
    assert "sk-ant-api03-" + "A" * 48 not in got["body"] and "[redacted " in got["body"]
    assert report["run_id"] == "run-1" and report["workflow"]["sha256"]
    assert signin.headers(ui["session"])["X-Haskap-Session"] not in got["body"], "no session in the report"


# The run report download is refused with 401 without a signed-in session.
def test_the_report_needs_the_owner_session(run_ui):
    req = urllib.request.Request(run_ui["base"] + "/api/run/run-1/report")
    try:
        urllib.request.urlopen(req, timeout=10)
        raise AssertionError("served without a session")
    except urllib.error.HTTPError as exc:
        assert exc.code == 401
