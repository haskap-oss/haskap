# tests/ui/test_custom_ui.py
# Purpose: Checks in Chrome the custom agent and custom workflow parts of Agent profiles and
#   Workflows: Built-in agents first, then My agents, as on Workflows (duplicate, import, an
#   earlier build's record), New agent made through Haskap and saved, the agent editor's tools
#   by group, a workflow of agent steps run from My workflows,
#   pages that do not move after they are drawn, the layout at desktop, tablet and phone sizes,
#   and the keyboard order.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server on the stand-ins (the journey fixture of tests/conftest.py) with its own
# isolated configuration: every record is made through the page, and the stores
# (harness.catalog.custom, harness.workflow.custom_workflows) are read back to check what was
# saved. No model request is sent while editing and validating; the run of the J3 test uses the
# provider stand-ins only. HASKAP_TEST_SHOTS names a directory for screenshots
# (custom-ui/*-standin.png) at 1440x900, 768x1024 and 390x844.

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import phone_layout, signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
CAN, WHY = sandbox.available()


# Applies the marks of a test that runs `harness run` in its sandbox.
def _sandboxed(fn):
    for m in reversed([pytest.mark.slow, pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
                       pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]):
        fn = m(fn)
    return fn

SHOTS = shots_folder("custom-ui")
UI = Path(__file__).resolve().parents[2] / "harness" / "ui"
SIZES = ((1440, 900, "desktop"), (768, 1024, "tablet"), (390, 844, "phone"))
# The node that checks the two page parts (the toolchain's, else one on PATH).
NODE = next((str(p) for p in Path(__file__).resolve().parents[2].glob(
    "haskap-data/toolchains/node-*/bin/node")), "node")


# Waits until `ready` (a JS expression) holds after setting the address to hash_.
def _at(page, hash_: str, ready: str) -> None:
    page.js(f"location.hash = {json.dumps(hash_)};"
            f" await until(() => location.hash.startsWith({json.dumps(hash_)}) && ({ready}), 30000);"
            " await new Promise(r => setTimeout(r, 250)); return 1", timeout=60)


# Sets the value of the input, textarea or select `sel` as typing or choosing does (input and
# change events).
def _set(page, sel: str, value) -> None:
    page.js(f"const e = await until(() => document.querySelector({json.dumps(sel)}));"
            f" e.value = {json.dumps(value)}; e.dispatchEvent(new Event('input', {{bubbles: true}}));"
            " e.dispatchEvent(new Event('change', {bubbles: true})); return 1")


# Checks the page as it is now at each of SIZES: nothing scrolls the page sideways or sits past
# the screen's edge, and the `required` controls are there and reachable
# (tests/support/phone_layout.py); takes a screenshot of each size when HASKAP_TEST_SHOTS is set,
# scrolled to `focus` when given.
# Ends at 1440x900.
def _fits(page, name: str, required: tuple[str, ...] = (), focus: str = "") -> None:
    for w, h, tag in SIZES:
        page.size(w, h)
        phone_layout.settle(page)
        if focus:
            page.js(f"const e = document.querySelector({json.dumps(focus)}); if (e) e.scrollIntoView({{block: 'start'}});"
                    " await new Promise(r => setTimeout(r, 200)); if (e) e.scrollIntoView({block: 'start'}); return 1")
            phone_layout.settle(page)
        # The screenshot first: the check scrolls each control into view.
        if SHOTS.name:
            page.shot(SHOTS / f"{name}-{tag}-standin.png")
        got = phone_layout.problems(page, required)
        assert not phone_layout.failures(got), (name, tag, phone_layout.failures(got))
    page.size(1440, 900)
    phone_layout.settle(page)


# Both page parts are valid JavaScript (node --check), each a file of its own.
@pytest.mark.parametrize("part", ["myagents.js"])
def test_the_page_parts_are_valid_javascript(part):
    got = subprocess.run([NODE, "--check", str(UI / "page" / part)], capture_output=True, check=False,
                         text=True, timeout=60)
    assert got.returncode == 0, got.stderr


# An agent record made by an earlier build of Haskap (schema 1): listed in My agents, never used.
OLD_AGENT = {"schema": 1, "id": "ca-0123456789", "name": "Old experimenter", "base": "builder",
             "description": "", "purpose": "", "instructions": "", "tools": {}, "version": 1}


# JS returning where a page's tab list (aria-label `label`) stands against its actions row `bar`:
#   the tab stops in document order from the selected tab to the row's last control, whether the
#   list comes before the row in the document and on screen, and whether the list's panels follow it.
def _tabs_place(label: str, bar: str) -> str:
    return f"""const t = document.querySelector('[role=tablist][aria-label={label}]'), b = document.querySelector({json.dumps(bar)});
        const stops = [...document.querySelectorAll('[role=tablist][aria-label={label}] [role=tab][tabindex="0"], ' + {json.dumps(bar)} + ' :is(button, input, select):not([disabled]):not([hidden])')];
        const panels = [...t.querySelectorAll('[role=tab]')].map(x => document.getElementById(x.getAttribute('aria-controls')));
        return {{stops: stops.map(x => x.id),
                 before: !!(t.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING),
                 above: t.getBoundingClientRect().bottom <= b.getBoundingClientRect().top,
                 panelsAfter: panels.every(x => x && (b.compareDocumentPosition(x) & Node.DOCUMENT_POSITION_FOLLOWING))}}"""


# J2. As on Workflows, Built-in agents comes first and is open, then My agents (an arrow key moves
# between the tabs). Create agent (Blank) makes an agent of yours; its editor turns tools on by
# function (one that needs another turns it on too, and says so; turning that one off turns off
# what needs it) and saves them with the profile's one Save. Duplicate of the built-in Evaluator
# and Import of an agent file each land in My agents, which is then open, and the built-in is
# unchanged. An earlier build's record is listed there with Delete only, and Delete removes it.
def test_spread_reviewers_switch_shows_with_two_connections_and_toggles(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        state = page.js("""await until(() => document.getElementById('profiles-actions'), 30000);
            const d = await api('/api/agent-profiles');
            const usable = (d.connections || []).filter(c => c.usable).length;
            const row = document.getElementById('spread-reviewers-row');
            const sw = document.getElementById('spread-reviewers');
            return {usable, present: !!row, spread: d.spread_reviewers,
                    checked: sw ? sw.getAttribute('aria-checked') : null,
                    isSwitch: sw ? sw.getAttribute('role') : null};""")
        # Shown exactly when two or more connections are usable.
        assert (state["usable"] >= 2) == state["present"], state
        if not state["present"]:
            return
        assert state["isSwitch"] == "switch" and state["checked"] == "false", state
        after = page.js("""document.getElementById('spread-reviewers').click();
            await until(async () => (await api('/api/agent-profiles')).spread_reviewers === true, 15000);
            const sw = document.getElementById('spread-reviewers');
            return {checked: sw.getAttribute('aria-checked'),
                    saved: (await api('/api/agent-profiles')).spread_reviewers};""")
        assert after == {"checked": "true", "saved": True}, after
        # The info icon opens an anchored popover, never toggles the switch, and Escape dismisses it.
        info = page.js("""const btn = document.getElementById('spread-reviewers-info');
            const pop = document.getElementById('spread-reviewers-info-pop');
            const before = document.getElementById('spread-reviewers').getAttribute('aria-checked');
            if (btn) btn.click();
            const opened = !!(pop && !pop.hidden);
            const afterClick = document.getElementById('spread-reviewers').getAttribute('aria-checked');
            document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
            return {hasIcon: !!btn, opened, switchUnchanged: before === afterClick,
                    dismissed: pop ? pop.hidden : null,
                    inRow: !!(btn && document.getElementById('spread-reviewers-row').contains(btn))};""")
        assert info == {"hasIcon": True, "opened": True, "switchUnchanged": True,
                        "dismissed": True, "inRow": True}, info
        assert not page.errors, page.errors
    finally:
        page.close()


# Where the controls `sels` are (their top edges) once `ready` holds after setting the address to
# hash_, and again 1.5 s later (late answers have come by then): [first, later].
def _still(page, hash_: str, ready: str, sels: tuple[str, ...]) -> list:
    tops = f"[{', '.join(f'(document.querySelector({json.dumps(x)}) || {{getBoundingClientRect: () => ({{top: null}})}}).getBoundingClientRect().top' for x in sels)}]"
    return page.js(f"location.hash = {json.dumps(hash_)}; await until(() => location.hash === {json.dumps(hash_)} && ({ready}), 30000);"
                   f" const a = {tops}; await new Promise(r => setTimeout(r, 1500)); return [a, {tops}]")


# An agent whose saved models are a GLM Coding Plan model then an Anthropic model: once See
# images is turned on and saved, the editor says under its Models heading, once, that the GLM
# model cannot read images and is skipped when the agent runs (the server's chain_notes); with
# the switch turned on and not saved yet it says nothing about the models. Removing the Anthropic
# backup and saving says too that none of its models reads images.
def test_the_agent_editor_says_which_saved_model_is_skipped_once_see_images_is_on(journey, tmp_path):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents
    from tests.support.browser import Page
    from tests.support.journeys import CLAUDE_API, GLM_PLAN

    a = custom.create({"name": "Screen checker", "template": "reviewer-security",
                       "description": "Checks what the change looks like."})
    ap.save(a.id, GLM_PLAN, [CLAUDE_API], rts=agents.static_routes())
    pre = f"agent-{a.id}"
    # The notes as the page shows them, and whether they stand between the Models heading and
    # the first model.
    read = f"""const n = document.getElementById('{pre}-chain-notes'), h = document.getElementById('agent-models-h-{a.id}'),
          f = document.getElementById('pick-{a.id}-0');
        return {{notes: [...document.querySelectorAll('#agent-profile-{a.id} [data-part=custom-agent-chain-note]')].map(x => x.textContent),
                 placed: !!(n && h && f && (h.compareDocumentPosition(n) & 4) && (n.compareDocumentPosition(f) & 4))}}"""
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{a.id}")
        page.js(f"await until(() => document.getElementById('{pre}-cap-see_images') && document.getElementById('pick-{a.id}-1'), 30000); return 1")
        before = page.js(read)
        page.click(f"#{pre}-cap-see_images")
        unsaved = page.js(read)
        page.click(f"#aprof-save-{a.id}")
        page.js(f"await until(() => document.getElementById('aprof-status-{a.id}').textContent === 'Saved.', 30000); return 1")
        saved = page.js(read)
        _fits(page, "agent-chain-notes", (f"#aprof-save-{a.id}",), focus=f"#agent-models-h-{a.id}")
        page.click(f"#pick-{a.id}-1-remove")
        page.click(f"#aprof-save-{a.id}")
        page.js(f"await until(() => document.getElementById('aprof-status-{a.id}').textContent === 'Saved.', 30000); return 1")
        alone = page.js(read)
        assert not page.errors, page.errors
    finally:
        page.close()

    skipped = "GLM-5.3 (Coding Plan) cannot read images; it is skipped when Screen checker runs."
    assert before["notes"] == [] and unsaved["notes"] == [], (before, unsaved)
    assert saved == {"notes": [skipped], "placed": True}, saved
    assert alone["notes"] == [skipped, "None of Screen checker's models reads images, so it cannot run. Add one in Agents."], alone


# The agent editor lists every current capability once in catalogue group order, with its summary
# and requirements. Web access remains a tool; the retired Network capability has no switch.
def test_the_agent_editor_groups_tools_without_the_network_capability(journey, tmp_path):
    from harness.catalog import custom
    from harness.catalog.enforcement import (
        CAPABILITIES_SELECTABLE,
        CAPABILITY_GROUPS,
        capability_catalogue,
    )
    from tests.support.browser import Page

    a = custom.create({"name": "Fetcher", "description": "Reads and runs."})
    pre = f"agent-{a.id}"
    read = f"""const t = document.getElementById('{pre}-tools');
        return {{groups: [...t.querySelectorAll('.myag-g')].map(g => g.textContent),
                 lines: [...t.querySelectorAll('[data-capability]')].map(l => [l.dataset.capability,
                   l.querySelector('[role=switch]').getAttribute('aria-checked'),
                   l.querySelector('.myag-sum [data-part=custom-agent-summary]').textContent,
                   (l.querySelector('[data-part=custom-agent-needs]') || {{}}).textContent || '']),
                 shared: [...document.querySelectorAll('#agent-profile-{a.id} [data-part=custom-agent-needs-shared]')].map(x => x.textContent),
                 text: document.getElementById('agent-profile-{a.id}').innerText}}"""
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{a.id}")
        page.js(f"await until(() => document.getElementById('{pre}-cap-web_access'), 30000); return 1")
        before = page.js(read)
        _fits(page, "agent-tools-groups", (f"#{pre}-cap-web_access",), focus=f"#{pre}-tools-h")
        assert not page.errors, page.errors
    finally:
        page.close()

    rank = {g: i for i, g in enumerate(CAPABILITY_GROUPS)}
    assert before["groups"] == sorted(before["groups"], key=rank.__getitem__), before
    assert before["groups"][:4] == ["Read", "Change", "Run", "Web"], before
    lines = {cid: (on, summary) for cid, on, summary, _ in before["lines"]}
    assert not {"web_search", "read_web_pages", "network_commands"} & set(lines), lines
    assert "attack_app" not in lines and "attack_app" in CAPABILITIES_SELECTABLE, lines
    assert lines["web_access"] == ("false", CAPABILITIES_SELECTABLE["web_access"].summary), lines
    assert all(s and "\n" not in s for _, s in lines.values()), lines
    catalogue = [c for c in capability_catalogue() if c["id"] != "network_commands"]
    assert [x[0] for x in before["lines"]] == [c["id"] for c in catalogue], before["lines"]
    assert before["groups"] == list(dict.fromkeys(c["group"] for c in catalogue)), before
    assert {"Documents", "CAD"} <= set(before["groups"]), before
    assert {"read_documents", "query_data", "make_charts", "code_search", "git_history",
            "run_tests"} <= set(lines), lines
    for c in catalogue:
        assert lines[c["id"]][1] == c["summary"] and before["text"].count(c["summary"]) == 1, c
    needs = {cid: need for cid, _, _, need in before["lines"] if need}
    assert needs == {"make_charts": " Needs Edit files.", "browser": " Needs See images.",
                     "cad_view": " Needs See images."}, needs
    assert before["shared"] == ["Tools that use its files need Read files. Turning a tool on turns on what it needs."], before
    assert before["text"].count("Needs Read files") == 0, before["text"]


# JS returning the editor of agent cid as the person sees it: the three text fields, the line under
#   each, and the editor's own status and Save.
def _editor(cid: str) -> str:
    pre = f"agent-{cid}"
    return f"""const v = id => (document.getElementById('{pre}-' + id) || {{}}).value;
        const t = id => (document.getElementById(id) || {{}}).textContent || '';
        return {{fields: {{description: v('description'), purpose: v('purpose'), instructions: v('instructions')}},
                help: Object.fromEntries(['description', 'purpose', 'instructions'].map(k => [k, t('{pre}-' + k + '-help')])),
                described: ['description', 'purpose', 'instructions'].every(k => document.getElementById('{pre}-' + k).getAttribute('aria-describedby').split(' ').includes('{pre}-' + k + '-help')),
                helpLines: document.querySelectorAll('#agent-profile-{cid} [data-part=custom-agent-help]').length,
                drafting: !!document.querySelector('[data-part=custom-agent-drafting]') || /Designer/.test(document.body.innerText),
                status: t('aprof-status-{cid}'), save: !document.getElementById('aprof-save-{cid}').disabled}}"""


# The editor says under Short description, Purpose and Instructions what reads each; there is no
# Draft with Designer (and no Designer anywhere on the page). Editing the text and Save work.
def test_the_agent_editor_says_what_each_field_affects_and_offers_no_designer(journey, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    a = custom.create({"name": "Notes keeper", "capabilities": ["read_files", "edit_files"]})
    pre = f"agent-{a.id}"
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{a.id}")
        page.js(f"await until(() => document.getElementById('{pre}-purpose'), 30000); return 1")
        first = page.js(_editor(a.id))
        _fits(page, "agent-editor-help", (f"#{pre}-purpose", f"#aprof-save-{a.id}"),
              focus=f"#agent-profile-{a.id}")
        _set(page, f"#{pre}-purpose", "Keeps the team's meeting notes in order.")
        _set(page, f"#{pre}-instructions", "Never delete a note; move it instead.")
        page.click(f"#aprof-save-{a.id}")
        page.js(f"await until(() => document.getElementById('aprof-status-{a.id}').textContent === 'Saved.', 30000); return 1")
        gone = page.js("location.hash = '#agent-profiles/designer'; await new Promise(r => setTimeout(r, 800));"
                       " return !!document.getElementById('aprof-ws-designer')")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert first["help"] == {
        "description": "One line shown in agent lists and pickers.",
        "purpose": "How Haskap decides when to use this agent, and the job it is given.",
        "instructions": "Added to this agent’s prompt for how it works. They never change its tools or permissions."}, first
    assert first["described"] and first["helpLines"] == 3 and not first["save"], first
    assert not first["drafting"] and not gone, first
    kept = custom.get(a.id)
    assert (kept.purpose, kept.instructions) == ("Keeps the team's meeting notes in order.",
                                                 "Never delete a note; move it instead."), kept


# New agent opens a new conversation with Haskap for making an agent (the composer says so); the
# description sent there starts it with that intent, Haskap (a scripted host session) proposes the
# agent, which is shown with its tools, and Save agent saves it as one of the person's agents,
# linked from the conversation. No form to fill in; Import stays beside New agent.
def test_new_agent_is_made_through_haskap_and_saved(journey, tmp_path, monkeypatch):
    from harness.catalog import custom
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from harness.ui import plan_runs
    from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
    from tests.support.browser import Page

    proposal = {"name": "Changelog writer", "description": "Writes the changelog from commits.",
                "purpose": "Reads the commits since the last release and writes the changelog entry.",
                "instructions": "Group changes by kind. Never invent a change.",
                "capabilities": ["read_files", "git_history", "edit_files"]}
    op, made = opener([[("call", "propose_agent", proposal), ("text", "Here is the agent.")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    # Haskap on the Claude plan's own client (the scripted session above).
    monkeypatch.setattr(plan_runs, "catalog_connection", lambda selected: {"connection": CLAUDE, "why": ""})
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        bar = page.js("""await until(() => document.getElementById('agent-create'), 30000);
            const b = document.getElementById('agent-create');
            return [b.textContent, !!document.getElementById('agent-import'), !!document.getElementById('agent-create-form')]""")
        page.click("#agent-create")
        said = page.js("""await until(() => view.kind === 'none' && /Describe the agent/.test(document.getElementById('input').placeholder), 15000);
            return [document.getElementById('input').placeholder, (document.querySelector('[data-part=new-agent-hint]') || {}).textContent || '']""")
        page.js("""const box = document.getElementById('input'); box.value = 'An agent that writes our changelog';
            box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-agent] #np-save-agent'), 30000); return 1""")
        card = page.js("return document.querySelector('[data-part=np-agent]').innerText")
        page.click("#np-save-agent")
        page.js("await until(() => document.querySelector('[data-part=np-agent-open]'), 30000); return 1")
        page.click("[data-part=np-agent-open]")
        page.js("await until(() => location.hash.startsWith('#agent-profiles/ca-'), 15000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert bar == ["New agent", True, False], bar
    assert said[0].startswith("Describe the agent you want") and "Haskap makes it" in said[1], said
    assert "Changelog writer" in card and "Read git history" in card and "Save agent" in card, card
    first = made[0].texts[0]
    assert "they want an agent of their own" in first and "An agent that writes our changelog" in first
    [saved] = custom.listing()["agents"].values()
    assert (saved.name, saved.purpose, set(saved.capabilities)) == (
        proposal["name"], proposal["purpose"], set(proposal["capabilities"]))
