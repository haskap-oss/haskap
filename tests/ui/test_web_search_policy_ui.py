# tests/ui/test_web_search_policy_ui.py
# Purpose: Checks who may search the web, on the pages in Chrome: each agent profile's
#   Web search, Settings > Web search, and a run's setup before Start.
# Used by: pytest (scripts/run_tests.py collects it); imported by
#   tests/ui/test_context_management_ui.py (OPUS, PHONE, _page, world).
#
# The run setup covers the run level, the allowance for a profile that is Off, and a
# required search that cannot run.
# The connections are simulated (tests/support/team_world.py): the Claude subscription,
# Kimi Code and the ChatGPT plan ready, the GLM Coding Plan turned off, a Kimi Platform
# key held; every agent on the Claude subscription. Nothing is sent to any provider:
# every search backend and runtime launch is watched, and saving or choosing must start
# none.
# HASKAP_TEST_SHOTS names a directory for screenshots (labelled -standin), at desktop
# and phone width.

from __future__ import annotations

import dataclasses
import json
import subprocess
import time
from pathlib import Path

import pytest

from harness.decide import spec_session
from harness.research import search_policy as sp
from harness.runtime import agent_profiles as ap
from harness.runtime import search_settings as ss
from tests.support import signin
from tests.support import team_world as tw
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("web-search-policy-ui")
OPUS = {"route": "claude-code", "model": "anthropic/claude-opus-5-5"}
SONNET = {"route": "claude-code", "model": "anthropic/claude-sonnet-5"}
TEAM = {"spec": OPUS, "research": OPUS, "builder": OPUS, "lead-builder": OPUS,
        "builder-helper": OPUS, "reviewer-security": OPUS, "reviewer-architecture": OPUS,
        "coordinator": OPUS, "test-engineer": OPUS, "documentation": OPUS,
        "dependency-check": OPUS, "escalation": OPUS, "evaluator": OPUS}
RUNTIMES = ("codex", "claude", "kimi")
PHONE = (390, 844)


# The journey UI with the simulated routes, every profile in TEAM saved on Claude Opus,
# and every search method of harness.research.search and helper_search replaced by a
# watcher; runtime CLI launches are recorded too.
# Returns: the journey dict plus the monkeypatch, the routes and `searches`, the list of
# searches or launches seen.
@pytest.fixture
def world(journey, monkeypatch):
    off = dataclasses.replace(tw.route("glm-coding"), switch=False)
    rts = tw.routes(monkeypatch, connected=("claude-code", "kimi-code", "chatgpt", "kimi"),
                    **{"glm-coding": off})
    for d in ap.PROFILES:
        ap.clear(d.id)
    for pid, s in TEAM.items():
        ap.save(pid, s, [], rts=rts)
    searches: list[str] = []
    from harness.research import helper_search, search

    for mod in (search, helper_search):
        for name in dir(mod):
            cls = getattr(mod, name)
            if isinstance(cls, type) and cls.__module__ == mod.__name__ and "search" in vars(cls):
                # Stand-in search method: records which class searched and fails the
                # test.
                def watched(self, *a, _n=f"{mod.__name__}.{name}", **k):
                    searches.append(_n)
                    raise AssertionError("a search was started")
                monkeypatch.setattr(cls, "search", watched)
    real = subprocess.Popen.__init__

    # Wraps Popen.__init__ to record a launch of a codex, claude or kimi runtime, then
    # starts the process as usual.
    def popen(self, args, *a, **k):
        argv = [args] if isinstance(args, (str, bytes)) else list(args or [])
        if argv and any(Path(str(argv[0])).name.startswith(r) for r in RUNTIMES):
            searches.append("launch " + Path(str(argv[0])).name)
        return real(self, args, *a, **k)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    return {**journey, "monkeypatch": monkeypatch, "rts": rts, "searches": searches}


# Opens a signed-in Chrome page of `size` at `path`.
# Returns: the Page.
def _page(ui, tmp_path, path, size=(1440, 900)):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=size[0], height=size[1])
    signin.open_signed_in(page, ui, path)
    return page


# When HASKAP_TEST_SHOTS is set, resizes the page to `size` if given, waits for
# `selector` and a settled team tree, scrolls it into view and saves a screenshot under
# SHOTS.
def _shot(page, name, selector, size=None):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    if size:
        page.size(*size)
    page.js(f"await new Promise(r => setTimeout(r, 300)); await until(() => document.querySelector({json.dumps(selector)})"
            " && !document.querySelector('ul.agent-tree[aria-busy=true]'), 30000);"
            " await new Promise(r => setTimeout(r, 600));"
            f" const e = document.querySelector({json.dumps(selector)}),"
            " c = document.getElementById('chat');"
            " if (e && c) c.scrollTop += e.getBoundingClientRect().top - c.getBoundingClientRect().top - 60;"
            " else if (e) e.scrollIntoView({block: 'start'});"
            " await new Promise(r => setTimeout(r, 400)); return 1")
    time.sleep(0.2)
    page.shot(SHOTS / name)


# Saves screenshots of the same view at desktop and at phone width, then restores the
# desktop size.
def _both(page, name, selector):
    _shot(page, f"{name}-desktop-standin.png", selector, (1440, 900))
    _shot(page, f"{name}-phone-standin.png", selector, PHONE)
    if SHOTS.name:
        page.size(1440, 900)


PROFILE = """const id = 'aprof-ws-' + %s;
  // A redraw can replace the card between two calls: wait for its current copy.
  await until(() => document.getElementById(id), 10000);
  const b = document.getElementById(id); if (!b) return null;
  const st = document.getElementById('aprof-status-' + %s);
  return {mode: b.dataset.mode, checked: (b.querySelector('input:checked') || {}).value,
    said: st ? st.innerText : '', text: b.innerText,
    // With the models, above the card's Save row, with only the
    // Context management between.
    before_save: !!b.nextElementSibling && (b.nextElementSibling.classList.contains('aprof-foot')
      || (b.nextElementSibling.classList.contains('cm-prof')
          && b.nextElementSibling.nextElementSibling.classList.contains('aprof-foot')))}"""


# A profile's Web search sits with its models and is saved only by the card's Save
# (Cancel restores it); changing the primary model keeps it, the overview tags each
# profile, the Evaluator is Off by default and the Task Planner Auto.
# No search is started.
@pytest.mark.usefixtures("web_search_on")
def test_each_profile_has_web_search_beside_its_models_and_switching_models_keeps_it(world, tmp_path):
    page = _page(world, tmp_path, "/#agent-profiles/research")
    try:
        page.js("await until(() => document.getElementById('aprof-ws-research'), 30000); return 1")
        got = page.js(PROFILE % (json.dumps("research"), json.dumps("research")))
        assert got["mode"] == "auto" and got["checked"] == "auto" and got["before_save"], got
        assert "Searches when the task needs current or outside information." in got["text"]
        # Saved with the card's Save, like the models: choosing alone saves nothing.
        page.click("label[for=aprof-ws-mode-research-off]")
        page.js("await until(() => document.getElementById('aprof-status-research').innerText === 'Unsaved changes.', 20000); return 1")
        assert ss.current().mode_of("research") == "auto"
        assert page.js("return document.getElementById('aprof-save-research').disabled") is False
        _both(page, "profile-web-search-unsaved", "#agent-profile-research")
        # Cancel puts it back.
        page.click("#aprof-cancel-research")
        got = page.js(PROFILE % (json.dumps("research"), json.dumps("research")))
        assert got["mode"] == "auto" and got["checked"] == "auto", got
        assert ss.current().mode_of("research") == "auto"
        page.click("label[for=aprof-ws-mode-research-off]")
        page.click("#aprof-save-research")
        page.js("await until(() => document.getElementById('aprof-status-research').innerText === 'Saved.', 20000); return 1")
        assert ss.current().mode_of("research") == "off"
        assert "Never searches, nor reads web pages." in page.js(
            "return document.getElementById('aprof-ws-research').innerText")
        _both(page, "profile-web-search", "#agent-profile-research")
        # Another primary model, saved: its Web search is what it was.
        assert ap.save("research", SONNET, [OPUS], rts=world["rts"])
        # The old page marked, so the wait is for the reloaded one.
        page.js("window.__before_reload = 1; location.reload(); return 1")
        page.js("await until(() => !window.__before_reload && document.getElementById('aprof-ws-research'), 30000); return 1")
        got = page.js(PROFILE % (json.dumps("research"), json.dumps("research")))
        assert got["mode"] == "off" and got["checked"] == "off", got
        assert ss.current().mode_of("research") == "off"
        # The overview names it; the Evaluator is Off by its role's default.
        page.js("location.hash = '#agent-profiles'; await until(() => document.getElementById('aprow-research'), 30000); return 1")
        rows = page.js("return Object.fromEntries([...document.querySelectorAll('[data-part=profile-row]')]"
                       ".map(a => [a.id.slice(6), (a.querySelector('[data-part=profile-web-search-tag]') || {}).innerText || '']))")
        assert rows["research"] == "Web search Off", rows
        assert rows["builder"] == "Web search Auto" and rows["evaluator"] == "Web search Off", rows
        _both(page, "profiles-overview-web-search", "#aprow-research")
        page.js("location.hash = '#agent-profiles/evaluator'; await until(() => document.getElementById('aprof-ws-evaluator'), 30000); return 1")
        got = page.js(PROFILE % (json.dumps("evaluator"), json.dumps("evaluator")))
        # The Evaluator can be given web search: Off by its role's default.
        assert got["mode"] == "off" and got["checked"] == "off", got
        assert "Never searches, nor reads web pages." in got["text"], got
        _both(page, "profile-evaluator-web-search", "#agent-profile-evaluator")
        # The Task Planner searches in its conversation when its setting lets
        # it: Auto by default (harness.research.planner_search). The Picture
        # reader keeps its "None" line (tests/ui/test_planner_search_profile_ui.py).
        page.js("location.hash = '#agent-profiles/spec'; await until(() => document.getElementById('aprof-ws-spec'), 30000); return 1")
        got = page.js(PROFILE % (json.dumps("spec"), json.dumps("spec")))
        assert got["checked"] == "auto" and "None:" not in got["text"], got
        _both(page, "profile-task-planner-web-search", "#agent-profile-spec")
        assert world["searches"] == [], "saving started no search"
        assert page.errors == [], page.errors
    finally:
        page.quit()


# Settings > Web search saves the fallback route, the per-run limit, paid search and the
# global switch, reads them back after a reload, and refuses a limit outside 1 to 100.
# The turned-off route cannot be the fallback and paid search is never offered as one;
# no search is started.
@pytest.mark.usefixtures("web_search_on")
def test_settings_web_search_round_trip_and_saving_starts_no_search(world, tmp_path):
    page = _page(world, tmp_path, "/#settings/search")
    try:
        page.js("await until(() => document.getElementById('web-search-settings'), 30000); return 1")
        got = page.js("return {enabled: document.getElementById('ws-enabled').checked,"
                      " paid: document.getElementById('ws-paid').checked,"
                      " limit: document.getElementById('ws-limit').value,"
                      " fallback: document.getElementById('ws-fallback').value,"
                      " options: [...document.querySelectorAll('#ws-fallback option')].map(o => [o.value, o.disabled, o.textContent]),"
                      " line: document.getElementById('ws-fallback-line').innerText}")
        assert got["enabled"] is True and got["paid"] is False and got["limit"] == "20"
        assert got["fallback"] == "" and got["options"][0] == ["", False, "Automatic"]
        opts = {o[0]: o[1] for o in got["options"]}
        # The turned-off route cannot be chosen; paid search is never a fallback.
        assert opts["glm-coding"] is True and opts["claude-code"] is False and "kimi" not in opts
        _both(page, "settings-web-search", "#web-search-settings")
        page.js("const s = document.getElementById('ws-fallback'); s.value = 'claude-code';"
                " s.dispatchEvent(new Event('change')); await until(() => document.getElementById('ws-settings-said').innerText.startsWith('Saved'), 20000);"
                " const n = document.getElementById('ws-limit'); n.value = '7'; n.dispatchEvent(new Event('change'));"
                " await until(() => document.getElementById('ws-settings-said').innerText === 'Saved: searches per run.', 20000); return 1")
        page.click("#ws-paid")
        page.js("await until(() => document.getElementById('ws-settings-said').innerText.startsWith('Saved: paid'), 20000); return 1")
        s = ss.current()
        assert (s.fallback, s.limit_per_run, s.paid_enabled, s.enabled) == ("claude-code", 7, True, True)
        page.js("location.reload(); return 1")
        got = page.js("await until(() => document.getElementById('ws-fallback'), 30000);"
                      " return [document.getElementById('ws-fallback').value, document.getElementById('ws-limit').value,"
                      " document.getElementById('ws-paid').checked]")
        assert got == ["claude-code", "7", True]
        # A value it cannot hold is refused, with why, and nothing changes.
        page.js("const n = document.getElementById('ws-limit'); n.value = '500'; n.dispatchEvent(new Event('change')); return 1")
        assert "from 1 to 100" in page.js("return document.getElementById('ws-settings-said').innerText")
        assert ss.current().limit_per_run == 7
        page.click("#ws-enabled")
        page.js("await until(() => document.getElementById('ws-settings-said').innerText.startsWith('Saved: web search off'), 20000); return 1")
        assert ss.current().enabled is False
        assert world["searches"] == [], "saving started no search"
        assert page.errors == [], page.errors
    finally:
        page.quit()


TICKET = ("# T-1: Compare CSV libraries.\n\n<!-- haskap-ticket v2 -->\n"
          "<!-- written 2026-01-01 00:00:00Z by spec -->\n\n## Problem\n\nWhich CSV library is "
          "current and maintained? Look up the latest releases.\n\n"
          "## Expected files\n\n- src/export.py\n\n"
          "## Definition of done\n\n1. The choice cites current sources.\n\n## Notes\n\n(none)\n")


# Writes the ticket TICKET and a ready Task Planner conversation recommending prepare,
# implement and independent-review, plus `rec`.
# Returns: the conversation's session id.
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
           "'ul.agent-tree[aria-busy=true]') && document.getElementById('run-ws'), 90000); return 1")
RUN = """const b = document.getElementById('run-ws'); if (!b) return null;
  return {mode: b.dataset.mode, checked: (b.querySelector('#run-ws-mode input:checked') || {}).value,
    allow: [...b.querySelectorAll('#run-ws-agents input[type=checkbox]')].map(i => [i.dataset.agent, i.checked]),
    summary: (document.getElementById('run-ws-summary') || {}).innerText || '',
    folded: !!document.getElementById('run-ws-each') && !document.getElementById('run-ws-each').open,
    lines: b.querySelectorAll('#run-ws-agents li').length,
    card: Object.fromEntries([...document.querySelectorAll('[data-part=agent-search]')].map(p => [p.id.slice(13),
      {permission: p.dataset.permission, text: p.innerText}])),
    agents: Object.fromEntries([...b.querySelectorAll('#run-ws-agents li')].map(li => [li.dataset.agent,
      {search: li.dataset.search, reason: li.dataset.reason, text: li.textContent}])),
    task: (document.getElementById('run-ws-task') || {}).innerText || '',
    connection: !!document.getElementById('run-search')}"""


# Waits until the run's Web search section shows `mode`, the team tree is settled and
# the JavaScript condition `extra` holds.
def _until_mode(page, mode, extra="true"):
    page.js("await until(() => { const b = document.getElementById('run-ws'); return b && b.dataset.mode === "
            + json.dumps(mode) + " && !document.querySelector('ul.agent-tree[aria-busy=true]') && (" + extra
            + "); }, 30000); return 1")


# In run setup, an agent whose profile is Off stays off when the run enables search
# until it is allowed by name; Disable turns search off for everyone and removes the
# connection choice.
# No search is started.
@pytest.mark.usefixtures("web_search_on")
def test_run_setup_controls_and_an_off_profile_needs_an_explicit_allowance(world, tmp_path):
    ss.save_profile("research", "off")
    sid = _task(world)
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        got = page.js(RUN)
        assert got["mode"] == "profile" and got["checked"] == "profile" and got["allow"] == [], got
        assert got["agents"]["research"]["reason"] == sp.PROFILE_OFF
        assert "Off: its profile has web search Off." in got["agents"]["research"]["text"]
        # Its card says the same permission first, and no route it may not use.
        card = got["card"]["research"]
        assert card["permission"] == "off" and card["text"] == "Web search: Off: its profile has web search Off.", card
        # One summary line; each agent folded away.
        assert "off by profile: Research" in got["summary"] and got["folded"], got
        # Auto wants search for this task, but the only agent it chose is Off:
        # the hint says so rather than reading against the summary.
        assert got["task"].startswith("Auto, for this task: ") and got["task"].endswith(
            "No agent set to Auto can search here; see each agent above."), got["task"]
        _both(page, "run-setup-summary", "#search")
        _both(page, "setup-agent-card-off", "#agent-research")
        # Enable for this run: Research is not silently allowed; it is named.
        page.click("label[for=run-ws-mode-enable]")
        _until_mode(page, "enable", "document.getElementById('run-ws-allow-research')")
        page.click("#run-ws-each summary")
        got = page.js(RUN)
        assert got["summary"].startswith("Search allowed for ") and got["summary"].endswith(
            "off by profile: Research, Security reviewer, Architecture reviewer."), got["summary"]
        # The reviewers, Off by default, are named too: only you can allow them.
        assert got["allow"] == [["research", False], ["security-reviewer", False],
                                ["design-reviewer", False]], got
        assert got["agents"]["research"]["search"] == "false"
        _both(page, "run-setup-off-override", "#search")
        page.click("#run-ws-allow-research")
        _until_mode(page, "enable", "document.querySelector('#run-ws-agents li[data-agent=research][data-search=true]')")
        got = page.js(RUN)
        assert got["allow"] == [["research", True], ["security-reviewer", False],
                                ["design-reviewer", False]]
        # The fold stays open across the check that redraws it.
        assert not got["folded"], got
        assert got["agents"]["research"]["reason"] == sp.OVERRIDE
        assert "you allowed it for this run" in got["agents"]["research"]["text"]
        # Allowed: the card says so, then the route it searches through.
        card = got["card"]["research"]
        assert card["permission"] == "allowed" and card["text"].startswith(
            "Web search: Allowed: its profile has web search Off; you allowed it for this run. Searches through "), card
        _both(page, "run-setup-override-allowed", "#search")
        # Disable for this run: nobody searches, the connection choice goes.
        page.click("label[for=run-ws-mode-disable]")
        _until_mode(page, "disable")
        got = page.js(RUN)
        assert all(a["search"] == "false" for a in got["agents"].values()) and not got["connection"]
        _both(page, "run-setup-disabled", "#search")
        assert world["searches"] == [], "choosing started no search"
        assert page.errors == [], page.errors
    finally:
        page.quit()


# A task that needs search with Research Off blocks Start with its reason and the offer
# to allow it; allowing it clears that block, and web search turned off in Settings
# blocks Start saying where to turn it on.
@pytest.mark.usefixtures("web_search_on")
def test_a_required_search_the_policy_rules_out_blocks_start_with_its_reason(world, tmp_path):
    ss.save_profile("research", "off")
    sid = _task(world, search_required=True)
    page = _page(world, tmp_path, f"/#setup/{sid}")
    try:
        page.js(SETTLED, timeout=120)
        why = page.js("await until(() => document.getElementById('start-blocked')"
                      " && !document.getElementById('start-blocked').hidden, 30000);"
                      " return {disabled: document.getElementById('start').disabled,"
                      " text: document.getElementById('start-blocked').innerText,"
                      " section: (document.querySelector('#search [data-part=search-blocked]') || {}).innerText || ''}")
        assert why["disabled"] is True, why
        assert why["text"].startswith("This task needs web search, and Research has web search Off"), why
        assert "Allow it for this run" in why["section"], why
        # A required search asks for the allowance in profile mode too.
        assert page.js(RUN)["allow"] == [["research", False]]
        _both(page, "required-search-blocked", "#search")
        page.click("#run-ws-allow-research")
        page.js("await until(() => !document.getElementById('start-blocked') || document.getElementById('start-blocked').hidden"
                " || !document.getElementById('start-blocked').innerText.startsWith('This task needs web search'), 30000); return 1")
        # Global off: absolute, and said with where to change it.
        ss.save({"enabled": False})
        page.click("label[for=run-ws-mode-enable]")
        page.js("await until(() => document.getElementById('run-ws-global-off'), 30000); return 1")
        text = page.js("await until(() => (document.getElementById('start-blocked') || {}).innerText"
                       " && document.getElementById('start-blocked').innerText.includes('turned off in Settings'), 30000);"
                       " return document.getElementById('start-blocked').innerText")
        assert "Turn it on to start" in text
        _both(page, "required-search-global-off", "#search")
        assert world["searches"] == []
        assert page.errors == [], page.errors
    finally:
        page.quit()


# Web search tags use the current theme foreground and explicit mode labels;
# edge styles distinguish On, Auto and Off without a fixed status color.
def test_profile_search_modes_use_legible_theme_colors_and_distinct_edges(world, tmp_path):
    assert ss.save_profile("evaluator", "on").get("ok", True) is not False
    assert ss.save_profile("research", "off").get("ok", True) is not False
    page = _page(world, tmp_path, "/#agent-profiles")
    try:
        page.js("await until(() => document.getElementById('aprow-evaluator'), 30000); return 1")
        got = page.js("""const tag = id => document.querySelector('#aprow-' + id + ' [data-part=profile-web-search-tag]');
          const of = id => { const t = tag(id); if (!t) return null;
            const s = getComputedStyle(t); return {text: t.innerText, on: t.classList.contains('ws-on'),
              color: s.color, weight: s.fontWeight, border: s.borderTopStyle,
              ink: getComputedStyle(document.body).color}; };
          return {evaluator: of('evaluator'), research: of('research'), builder: of('builder')}""")
        on, off = got["evaluator"], got["research"]
        assert on["text"] == "Web search On" and on["on"], got
        assert off["text"] == "Web search Off" and not off["on"], got
        assert on["color"] == off["color"] == on["ink"], got
        assert on["border"] == "double" and off["border"] == "solid", got
        auto = got["builder"]
        assert auto["text"] == "Web search Auto" and auto["color"] == on["color"], got
        assert auto["border"] == "dashed", got
        assert int(auto["weight"]) < int(on["weight"]), got
        _both(page, "profiles-overview-web-search-on", "#aprow-evaluator")
        assert page.errors == [], page.errors
    finally:
        page.quit()
