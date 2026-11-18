# tests/ui/test_custom_ui.py
# Purpose: Checks in Chrome the custom agent and custom workflow parts of Agent profiles and
#   Workflows: Built-in agents first, then My agents, as on Workflows (create, duplicate, import,
#   an earlier build's record), the agent editor's tools by group, My workflows and Create
#   workflow (a conversation with Designer), a workflow of agent steps run from My workflows,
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


# JS that keeps each answer of POST /api/custom/agents/draft the page receives, with what it sent,
# in window.__drafts.
KEEP_DRAFTS = """window.__drafts = []; const f0 = window.fetch;
    window.fetch = async (u, o) => { const r = await f0(u, o);
      if (String(u).includes('/api/custom/agents/draft')) window.__drafts.push({sent: JSON.parse(o.body), got: await r.clone().json()});
      return r; }; return 1"""


# JS returning the editor of agent cid as the person sees it: the three text fields, the line under
#   each, the Draft with Designer panel and the editor's own status and Save.
def _editor(cid: str) -> str:
    pre = f"agent-{cid}"
    return f"""const v = id => (document.getElementById('{pre}-' + id) || {{}}).value;
        const t = id => (document.getElementById(id) || {{}}).textContent || '';
        const d = document.getElementById('{pre}-draft');
        return {{fields: {{description: v('description'), purpose: v('purpose'), instructions: v('instructions')}},
                help: Object.fromEntries(['description', 'purpose', 'instructions'].map(k => [k, t('{pre}-' + k + '-help')])),
                described: ['description', 'purpose', 'instructions'].every(k => document.getElementById('{pre}-' + k).getAttribute('aria-describedby').split(' ').includes('{pre}-' + k + '-help')),
                helpLines: document.querySelectorAll('#agent-profile-{cid} [data-part=custom-agent-help]').length,
                panel: {{hidden: d.hidden, state: d.dataset.state, said: t('{pre}-draft-status'), undo: !document.getElementById('{pre}-draft-undo').hidden,
                        link: (document.getElementById('{pre}-draft-designer') || {{}}).hash || '', err: t('{pre}-draft-notes-err')}},
                status: t('aprof-status-{cid}'), save: !document.getElementById('aprof-save-{cid}').disabled,
                drafts: window.__drafts || []}}"""


# The editor says under Short description, Purpose and Instructions what reads each. Draft with
# Designer is closed until opened; empty notes are refused on the page; with no model for
# Designer the route's own reason is said, with a link to Designer, and nothing in the editor
# changes. Writing the text by hand and Save work as before.
def test_the_agent_editor_says_what_each_field_affects_and_drafting_needs_a_model(journey, tmp_path):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.workflow import drafting
    from tests.support.browser import Page

    ap.clear(drafting.PROFILE)
    a = custom.create({"name": "Notes keeper", "capabilities": ["read_files", "edit_files"]})
    pre = f"agent-{a.id}"
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{a.id}")
        page.js(f"await until(() => document.getElementById('{pre}-draft-open'), 30000); return 1")
        page.js(KEEP_DRAFTS)
        first = page.js(_editor(a.id))
        _fits(page, "agent-editor-help", (f"#{pre}-draft-open", f"#{pre}-purpose", f"#aprof-save-{a.id}"),
              focus=f"#agent-profile-{a.id}")
        page.click(f"#{pre}-draft-open")
        page.click(f"#{pre}-draft-go")
        empty = page.js(_editor(a.id))
        _set(page, f"#{pre}-draft-notes", "Keeps meeting notes tidy; never deletes a note.")
        page.click(f"#{pre}-draft-go")
        page.js(f"await until(() => document.getElementById('{pre}-draft').dataset.state === 'no_model', 60000); return 1")
        no_model = page.js(_editor(a.id))
        _fits(page, "agent-draft-no-model", (f"#{pre}-draft-go", f"#{pre}-draft-designer"), focus=f"#{pre}-draft")
        # By hand, as before.
        _set(page, f"#{pre}-purpose", "Keeps the team's meeting notes in order.")
        _set(page, f"#{pre}-instructions", "Never delete a note; move it instead.")
        page.click(f"#aprof-save-{a.id}")
        page.js(f"await until(() => document.getElementById('aprof-status-{a.id}').textContent === 'Saved.', 30000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert first["help"] == {
        "description": "One line shown in agent lists and pickers.",
        "purpose": "How the Task Planner and Designer decide when to use this agent, and the job it is given.",
        "instructions": "Added to this agent’s prompt for how it works. They never change its tools or permissions."}, first
    assert first["described"] and first["helpLines"] == 3, first
    assert first["panel"]["hidden"] and first["panel"]["state"] == "idle" and not first["save"], first
    assert empty["panel"]["err"] == "Write a few notes about the agent first." and empty["drafts"] == [], empty
    sent, got = no_model["drafts"][0]["sent"], no_model["drafts"][0]["got"]
    assert len(no_model["drafts"]) == 1 and got["kind"] == "no_model" and got["requests"] == 0, no_model
    assert sent == {"notes": "Keeps meeting notes tidy; never deletes a note.", "name": "Notes keeper",
                    "capabilities": ["read_files", "edit_files"]}, sent
    assert no_model["panel"]["said"] == got["message"] + " Open Designer", no_model
    assert no_model["panel"]["link"] == "#agent-profiles/designer", no_model
    assert no_model["fields"] == first["fields"] and not no_model["save"], no_model
    kept = custom.get(a.id)
    assert (kept.purpose, kept.instructions) == ("Keeps the team's meeting notes in order.",
                                                 "Never delete a note; move it instead."), kept


# Provides `plan_ui_for(route)`, the real UI on that subscription plan's stand-ins; stopped after.
@pytest.fixture
def plan_ui_for(tmp_path, monkeypatch):
    from tests.support.planner_world import plan_ui_factory

    yield from plan_ui_factory(tmp_path, monkeypatch)


# Applies the marks of a test on the pinned Codex runtime in the sandbox.
def _on_codex(fn):
    from tests.support.plan_standin import needs_codex

    for m in (pytest.mark.slow, pytest.mark.toolchain, needs_codex(),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")):
        fn = m(fn)
    return fn


# Draft with Designer on the ChatGPT plan (the real drafting child and Codex runtime; the plan's
# Responses API stand-in answers as Designer): the draft fills Short description, Purpose and
# Instructions as unsaved edits, says its model and its one request, and saves nothing. Undo
# draft puts back the person's text. A second draft, changed by the person, is saved by Save
# exactly as shown. No run starts.
@_on_codex
def test_draft_with_designer_fills_the_fields_unsaved_and_save_keeps_what_is_shown(plan_ui_for, tmp_path):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.workflow import drafting
    from tests.support.browser import Page
    from tests.support.plan_standin import fill
    from tests.support.standin_responses import text

    ui, plan = plan_ui_for("chatgpt")
    ap.save(drafting.PROFILE, {"route": "chatgpt", "model": "openai/gpt-5.6-terra"}, [])
    a = custom.create({"name": "Migration reviewer", "purpose": "Looks at migrations.",
                       "capabilities": ["read_files", "run_commands"]})
    pre = f"agent-{a.id}"
    draft = {"description": "Reviews SQL migrations for safety.",
             "purpose": "Checks each SQL migration before it ships and names its risks.",
             "instructions": "Read the migration. Name each risk. Never run it."}
    seen: list[dict] = []

    # The stand-in Designer: the agent's text, in the request's own schema.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "instructions" not in (schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not a draft"}}
        seen.append(body)
        return text(json.dumps(fill(draft, schema)))

    plan.api.script = answer
    wait_done = (f"await until(() => document.getElementById('{pre}-draft').dataset.state === 'done', 240000); return 1")
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, ui, f"/#agent-profiles/{a.id}", session=ui["session"])
        page.js(f"await until(() => document.getElementById('{pre}-draft-open'), 30000); return 1")
        page.js(KEEP_DRAFTS)
        page.click(f"#{pre}-draft-open")
        _set(page, f"#{pre}-draft-notes", "Reviews SQL migrations; never runs them.")
        page.click(f"#{pre}-draft-go")
        drafting_now = page.js(f"return document.getElementById('{pre}-draft').dataset.state")
        page.js(wait_done, timeout=300)
        done = page.js(_editor(a.id))
        first_requests = len(seen)
        stored_unsaved = custom.get(a.id)
        _fits(page, "agent-drafted", (f"#{pre}-draft-undo", f"#aprof-save-{a.id}"), focus=f"#{pre}-draft")
        page.click(f"#{pre}-draft-undo")
        undone = page.js(_editor(a.id))
        page.click(f"#{pre}-draft-go")
        page.js(wait_done, timeout=300)
        _set(page, f"#{pre}-instructions", draft["instructions"] + "\nSay which table each risk touches.")
        shown = page.js(_editor(a.id))
        page.click(f"#aprof-save-{a.id}")
        page.js(f"await until(() => document.getElementById('aprof-status-{a.id}').textContent === 'Saved.', 30000); return 1")
        after = page.js(_editor(a.id))
        assert not page.errors, page.errors
    finally:
        page.close()

    assert drafting_now == "drafting", drafting_now
    assert done["fields"] == draft and done["panel"]["undo"], done
    assert done["panel"]["said"].startswith("Drafted by ") and "(1 request)" in done["panel"]["said"], done
    assert done["panel"]["said"].endswith("Nothing is saved yet."), done
    assert done["status"] == "Unsaved changes." and done["save"], done
    assert done["drafts"][0]["got"]["requests"] == 1 and first_requests == 1, (done, first_requests)
    assert done["drafts"][0]["sent"]["name"] == "Migration reviewer", done
    assert "Reviews SQL migrations; never runs them." in json.dumps(seen[0]) and "Run commands" in json.dumps(seen[0])
    # Nothing saved by the draft.
    assert (stored_unsaved.description, stored_unsaved.purpose, stored_unsaved.instructions) == (
        "", "Looks at migrations.", ""), stored_unsaved
    assert undone["fields"] == {"description": "", "purpose": "Looks at migrations.", "instructions": ""}, undone
    assert not undone["save"] and not undone["panel"]["undo"], undone
    # Save keeps exactly what was shown.
    saved = custom.get(a.id)
    assert {"description": saved.description, "purpose": saved.purpose,
            "instructions": saved.instructions} == shown["fields"], (saved, shown)
    assert shown["fields"]["instructions"].endswith("Say which table each risk touches."), shown
    assert len(seen) == 2 and not after["panel"]["undo"] and after["fields"] == shown["fields"], after
    assert not ui["state"].started

