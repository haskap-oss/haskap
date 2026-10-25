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
@pytest.mark.parametrize("part", ["myagents.js", "myworkflows.js"])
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
        const stops = [...document.querySelectorAll('[role=tablist][aria-label={label}] [role=tab][tabindex="0"], ' + {json.dumps(bar)} + ' :is(button, input, select):not([disabled])')];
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


def test_built_in_agents_come_first_and_what_is_made_lands_in_my_agents(journey, tmp_path):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from tests.support.browser import Page

    store = custom.store_dir()
    store.mkdir(parents=True, exist_ok=True)
    (store / "ca-0123456789.json").write_text(json.dumps(OLD_AGENT))
    evaluator_before = ap.BY_ID["evaluator"]
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        first = page.js("""await until(() => document.getElementById('agents-tab-mine')
              && document.querySelector('[data-part=agent-unusable]'), 30000);
            return {tabs: [...document.querySelectorAll('[role=tablist][aria-label=Agents] [role=tab]')].map(t => [t.id, t.getAttribute('aria-selected'), t.tabIndex]),
                    labels: [...document.querySelectorAll('[role=tablist][aria-label=Agents] [role=tab]')].map(t => t.textContent),
                    builtinShown: !document.getElementById('agent-profiles').hidden,
                    mineShown: !document.getElementById('my-agents').hidden}""")
        _fits(page, "agents-built-in-first", ("#agents-tab-builtin", "#agents-tab-mine", "#aprow-builder"), focus="[role=tablist][aria-label=Agents]")
        agents_place = page.js(_tabs_place("Agents", "#profiles-actions"))
        notice_after = page.js("""const n = document.getElementById('defaults-notice');
            return !n || !!(document.querySelector('[role=tablist][aria-label=Agents]').compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING)""")
        # The arrow key moves to My agents, as on Workflows.
        page.js("""const t = document.getElementById('agents-tab-builtin'); t.focus();
            t.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true})); return 1""")
        keyed = page.js("""return {focus: document.activeElement.id,
            selected: document.getElementById('agents-tab-mine').getAttribute('aria-selected'),
            builtinHidden: document.getElementById('agent-profiles').hidden,
            old: document.querySelector('[data-part=agent-unusable]').innerText,
            oldButtons: [...document.querySelectorAll('[data-part=agent-unusable] button')].map(b => b.textContent)}""")
        _fits(page, "agents-my-agents-earlier-record", ("#agent-create", "[data-part=agent-unusable-delete]"), focus="[role=tablist][aria-label=Agents]")
        # Delete the earlier build's record.
        page.click("[data-part=agent-unusable-delete]")
        page.click("#custom-delete-confirm")
        page.js("await until(() => !document.querySelector('[data-part=agent-unusable]')"
                " && document.getElementById('my-agents-empty') && !document.getElementById('my-agents-empty').hidden, 30000); return 1")
        old_gone = not (store / "ca-0123456789.json").exists()
        _fits(page, "agents-my-agents-empty", ("#agent-create", "#agents-tab-builtin"), focus="[role=tablist][aria-label=Agents]")
        # Create agent, from Blank.
        page.click("#agent-create")
        page.js("await until(() => document.getElementById('agent-new-template')); return 1")
        _fits(page, "create-agent", ("#agent-new-save",), focus="#agent-create-form")
        page.click("#agent-new-save")
        err = page.js("return await until(() => document.getElementById('agent-new-name-err').textContent)")
        _set(page, "#agent-new-name", "Experiment runner")
        _set(page, "#agent-new-description", "Runs and records computational experiments.")
        page.click("#agent-new-save")
        cid = page.js("await until(() => /^#agent-profiles\\/ca-[0-9a-f]+$/.test(location.hash), 30000);"
                      " return location.hash.split('/')[1]")
        pre = f"agent-{cid}"
        page.js(f"await until(() => document.getElementById('{pre}-cap-read_files'), 30000); return 1")
        sw = f"""return Object.fromEntries([...document.querySelectorAll('#{pre}-tools [role=switch]')]
            .map(b => [b.id.replace('{pre}-cap-', ''), b.getAttribute('aria-checked') === 'true']))"""
        started = page.js(sw)
        groups = page.js(f"return [...document.querySelectorAll('#{pre}-tools .myag-g')].map(g => g.textContent)")
        # Read files off: nothing needs it yet. Run commands on: Read files comes back on, and is said.
        page.click(f"#{pre}-cap-read_files")
        page.click(f"#{pre}-cap-run_commands")
        on_too = page.js(f"return [document.getElementById('{pre}-tools-also').textContent, {sw[7:]}]")
        page.click(f"#{pre}-cap-edit_files")
        # Read files off again: Edit files and Run commands go off with it, and that is said.
        page.click(f"#{pre}-cap-read_files")
        off_too = page.js(f"return [document.getElementById('{pre}-tools-also').textContent, {sw[7:]}]")
        page.click(f"#{pre}-cap-edit_files")
        page.click(f"#{pre}-cap-run_commands")
        _set(page, f"#{pre}-purpose", "Tests a hypothesis with computations Haskap runs.")
        _set(page, f"#{pre}-instructions", "State the hypothesis, run only permitted computations and report uncertainty.")
        notes = page.js(f"""const c = document.getElementById('agent-profile-{cid}');
            return {{note: (c.querySelector('[data-part=custom-agent-note]') || {{}}).textContent || '',
                    spending: (c.innerText.match(/spending/gi) || []).length,
                    waits: !!document.querySelector('#{pre}-checked .myag-hint')}}""")
        _fits(page, "custom-agent-editor", (f"#aprof-save-{cid}", f"#{pre}-cap-edit_files"), focus=f"#agent-profile-{cid}")
        page.click(f"#aprof-save-{cid}")
        page.js(f"await until(() => document.getElementById('aprof-status-{cid}').textContent === 'Saved.', 30000); return 1")
        after_save = page.js(f"""return {{where: (document.getElementById('{pre}-where') || {{}}).innerText || '',
            holds: (document.querySelector('#{pre}-holds > summary') || {{}}).innerText || ''}}""")
        _fits(page, "custom-agent-editor-saved", (f"#aprof-save-{cid}",), focus=f"#{pre}-tools-h")
        saved = custom.get(cid)
        # Duplicate the built-in Evaluator: the copy opens, in My agents.
        _at(page, "#agent-profiles/evaluator", "document.getElementById('aprof-duplicate-evaluator')")
        page.click("#aprof-duplicate-evaluator")
        copy = page.js(f"await until(() => /^#agent-profiles\\/ca-/.test(location.hash) && location.hash !== '#agent-profiles/{cid}', 30000);"
                       " return location.hash.split('/')[1]")
        # Import an agent file (this agent's export, under another name).
        doc = custom.export_agent(cid)
        doc["agent"]["name"] = "Imported runner"
        page.js(f"customImportFile({json.dumps(doc)}, null); return 1")
        page.js("await until(() => document.getElementById('custom-import-confirm'), 30000); return 1")
        preview = page.js("return document.querySelector('.sheet').innerText")
        _fits(page, "import-agent-preview", ("#custom-import-confirm",))
        page.click("#custom-import-confirm")
        imported = page.js(f"await until(() => /^#agent-profiles\\/ca-/.test(location.hash) && !['{cid}', '{copy}'].includes(location.hash.split('/')[1]), 30000);"
                           " return location.hash.split('/')[1]")
        # The overview: My agents, selected, with the three.
        _at(page, "#agent-profiles", "document.getElementById('my-agents-list')")
        mine = page.js("""return {selected: document.getElementById('agents-tab-mine').getAttribute('aria-selected'),
            rows: [...document.querySelectorAll('#my-agents-list [data-part=profile-row]')].map(a => a.id.replace('aprow-', '')),
            line: document.querySelector('#my-agents-list #aprow-""" + cid + """ [data-part=profile-purpose]').innerText,
            count: document.getElementById('agents-mine-count').textContent,
            builtinHidden: document.getElementById('agent-profiles').hidden}""")
        _fits(page, "agents-my-agents", ("#agents-tab-builtin", f"#aprow-{cid}"), focus="[role=tablist][aria-label=Agents]")
        # Built-in agents: the groups, without your agents.
        page.click("#agents-tab-builtin")
        builtin = page.js("""return {groups: [...document.querySelectorAll('#agent-profiles [data-part=profile-group] > h3')].map(h => h.innerText),
            custom: [...document.querySelectorAll('#agent-profiles [data-part=profile-row]')].filter(a => /aprow-ca-/.test(a.id)).length}""")
        _fits(page, "agents-built-in", ("#agents-tab-mine", "#aprow-builder"), focus="[role=tablist][aria-label=Agents]")
        _at(page, "#workflows", "document.getElementById('workflow-create')")
        workflows_place = page.js(_tabs_place("Workflows", "#workflow-filters"))
        assert not page.errors, page.errors
    finally:
        page.close()

    assert first["tabs"] == [["agents-tab-builtin", "true", 0], ["agents-tab-mine", "false", -1]], first
    assert first["labels"] == ["Built-in agents", "My agents (1)"], first
    assert first["builtinShown"] and not first["mineShown"], first
    # Placed as on Workflows: the tabs, then the actions row (Create first, then Import), then the panels.
    for place in (agents_place, workflows_place):
        assert place["before"] and place["above"] and place["panelsAfter"], (agents_place, workflows_place)
    assert agents_place["stops"][:3] == ["agents-tab-builtin", "agent-create", "agent-import"], agents_place
    assert workflows_place["stops"][0] == "wf-tab-builtin" and workflows_place["stops"][-2:] == ["workflow-create", "workflow-import"], workflows_place
    assert notice_after, "the setup notice stays with the actions row, below the tabs"
    assert keyed["focus"] == "agents-tab-mine" and keyed["selected"] == "true" and keyed["builtinHidden"], keyed
    assert "Made by an earlier build: recreate it." in keyed["old"] and keyed["oldButtons"] == ["Delete"], keyed
    assert old_gone
    assert err == "Give the agent a name.", err
    assert groups and groups[0] == "Read", groups
    assert started["read_files"] and not started["edit_files"] and not started["run_commands"], started
    assert on_too[0] == "Read files is on too: Run commands needs it.", on_too
    assert on_too[1]["read_files"] and on_too[1]["run_commands"], on_too
    assert off_too[0] == "Edit files and Run commands are off too: they need Read files.", off_too
    assert not any(off_too[1][k] for k in ("read_files", "edit_files", "run_commands")), off_too
    assert notes["note"].startswith("Its tools decide what it may do") and notes["spending"] == 1, notes
    assert notes["waits"], notes
    assert saved is not None and saved.name == "Experiment runner"
    assert {"read_files", "edit_files", "run_commands"} <= set(saved.capabilities), saved.capabilities
    assert saved.instructions.startswith("State the hypothesis"), saved.instructions
    assert after_save["where"].startswith("Roles it can take:"), after_save
    assert "enforced" in after_save["holds"], after_save
    dup = custom.get(copy)
    assert dup is not None and dup.template == "evaluator", dup
    assert ap.BY_ID["evaluator"] == evaluator_before
    assert "Imported runner" in preview, preview
    assert mine["selected"] == "true" and mine["builtinHidden"], mine
    assert mine["rows"] == [cid, copy, imported] and mine["count"] == "(3)", mine
    # The list shows the agent's Short description, not its Purpose.
    assert mine["line"] == "Runs and records computational experiments.", mine
    assert builtin["custom"] == 0 and builtin["groups"], builtin


# J3: two agents of yours (a Change maker from the Builder on a Claude model and a Change
# checker from the Architecture reviewer on an OpenAI model) are made on Agent profiles; a workflow of
# them (the maker's step, then the checker reviews step 1 and may send it back once) is saved as
# Designer's Approve saves it (the conversation is tests/journeys/test_custom_journeys.py's
# journey D, on a subscription stand-in); "Use in a new task" on its card in My workflows opens
# a conversation with the Task Planner stand-in, and the saved workflow is started
# for that task through the server's routes (the planner does not propose agent steps yet). The
# run on the stand-ins reaches your approval; its definition holds the workflow and both agents;
# the checker's step got the maker's candidate (a real hand-off); each agent's instructions are
# in its own calls only; nothing is published.
@_sandboxed
def test_a_workflow_of_your_agents_runs_from_my_workflows(journey, tmp_path):
    from harness.decide import spec_session
    from harness.github import client as gh
    from harness.workflow import custom_workflows as cw
    from harness.workflow import definition as wfdef
    from tests.journeys.test_custom_journeys import (
        SONNET,
        TERRA,
        make_agent,
        start_custom,
    )
    from tests.journeys.test_ui_journey import CONNECT_GITHUB, _repo_row
    from tests.support.browser import Page
    from tests.support.github_world import FULL, TOKEN

    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey)
        page.js(CONNECT_GITHUB)
        page.js(f"const i = document.querySelector('input[type=password]'); i.value = '{TOKEN}';"
                " document.querySelector('[role=dialog] [data-part=github-connect]').click();"
                f" (await until(() => document.querySelector({_repo_row(FULL)!r}))).click();"
                " (await until(() => document.querySelector('[data-part=github-access] [data-part=access-continue]'), 60000)).click();"
                " return 1")
        maker = make_agent(page, "builder", "Change maker", "Makes the change with its tests.",
                           "Make the smallest change that fixes the task, with a test for it.", SONNET)
        checker = make_agent(page, "reviewer-architecture", "Change checker", "Checks the change against the task.",
                             "Check the change against every acceptance criterion; ask for changes when one fails.", TERRA)
        page.js("document.querySelectorAll('#toasts > *').forEach(t => t.remove()); return 1")
        # Saved as Designer's Approve saves a proposal that passed Haskap's check.
        cfg = journey["state"]._workflow_config()
        wid = cw.create({"name": "Make and check", "stages": [
            {"type": "agent", "id": "s1", "agent": maker,
             "assignment": "Fix the task's bug and add a test for it."},
            {"type": "agent", "id": "s2", "agent": checker, "do": "review", "of": "s1",
             "assignment": "Check the change against the acceptance criteria."}]},
            config=cfg, config_path=journey["state"].config_path).id
        stored = cw.get(wid)
        _at(page, "#workflows", "document.getElementById('wf-tab-mine')")
        page.js("if (document.getElementById('wf-tab-mine').getAttribute('aria-selected') !== 'true') document.getElementById('wf-tab-mine').click(); return 1")
        line = page.js(f"return (await until(() => document.querySelector('#mywf-{wid} [data-part=my-workflow-stages]'), 30000)).textContent")
        _fits(page, "workflows-mine-agent-steps", (f"#mywf-use-{wid}",))
        page.click(f"#mywf-use-{wid}")
        page.js("await until(() => location.hash === '' && document.getElementById('new-task-workflow'), 30000); return 1")
        page.js("const i = document.getElementById('input');"
                " i.value = 'Pagination drops the last partial page in total_pages.';"
                " document.getElementById('send').click();"
                " await until(() => document.body.textContent.includes('return 0 or 1?'), 90000);"
                " await until(() => (document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled), 30000);"
                " i.value = 'No pages; raise ValueError.'; document.getElementById('send').click();"
                " await until(() => document.getElementById('plan-details'), 90000); return 1", timeout=240)
        card = page.js("return document.getElementById('plan-details').closest('.plan-card').innerText")
        # The saved workflow is started through the server's own routes (its parameters, the
        # workflow check, Start), as journey B does: the Task Planner does not propose a
        # workflow of agent steps yet (its plan names the built-in workflows instead).
        sid = page.js("return view.id")
        ticket = spec_session.load(journey["state"].tickets_root, sid).ticket_path
        run_id, definition = start_custom(page, sid, wid, ticket, "j3-agent-steps")
        page.js(f"location.hash = '#run/{run_id}'; await until(() => document.querySelector("
                "'[data-part=run-summary][data-state=awaiting_approval], [data-part=run-summary][data-state=failed],"
                " [data-part=run-summary][data-state=report_ready]'), 300000); return 1", timeout=330)
        state = page.js("return document.querySelector('[data-part=run-summary]').dataset.state")
        _fits(page, "run-of-agent-steps", ())
        fake = gh.urllib_transport
        assert not page.errors, page.errors
    finally:
        page.close()

    assert [s.type for s in stored.stages] == ["agent", "agent"], stored
    assert stored.stages[1].do == "review" and stored.stages[1].of == stored.stages[0].id, stored
    assert line.startswith("Change maker") and "Change checker" in line, line
    assert card, card
    run_dir = Path(journey["tmp"]) / "runs" / run_id
    saved = wfdef.load_saved(run_dir)
    params = saved["parameters"]
    assert params["custom_workflow"]["id"] == wid and set(params["custom_agents"]) == {maker, checker}
    assert definition["parameters"]["custom_agents"] == params["custom_agents"]
    assert state == "awaiting_approval", state
    # A real hand-off: the checker reviewed the candidate commit the maker made (each step's
    # record, loop/artifacts/<step>-<iteration>-<visit>.json), on its own model, and accepted it.
    made_rec = json.loads((run_dir / "loop" / "artifacts" / "s1-1-1.json").read_text())
    checked_rec = json.loads((run_dir / "loop" / "artifacts" / "s2-1-1.json").read_text())
    assert made_rec["commit"] and checked_rec["commit"] == made_rec["commit"], (made_rec, checked_rec)
    assert (made_rec["model"], checked_rec["model"]) == (SONNET["model"], TERRA["model"])
    assert checked_rec["output"]["verdict"] == "accept", checked_rec
    # Each agent's instructions are in its own conversations only (an agent step's opening
    # events hold them).
    opened = {c.name: "".join(e.read_text() for e in (c / "events").glob("event-0000[01]-*.json"))
              for c in (run_dir / "conversations").iterdir() if (c / "events").is_dir()}
    made = {k for k, t in opened.items() if "smallest change" in t}
    checked = {k for k, t in opened.items() if "every acceptance criterion" in t}
    assert made and checked and not made & checked, (made, checked)
    # Nothing was published.
    assert fake.pulls == []


# Where the controls `sels` are (their top edges) once `ready` holds after setting the address to
# hash_, and again 1.5 s later (late answers have come by then): [first, later].
def _still(page, hash_: str, ready: str, sels: tuple[str, ...]) -> list:
    tops = f"[{', '.join(f'(document.querySelector({json.dumps(x)}) || {{getBoundingClientRect: () => ({{top: null}})}}).getBoundingClientRect().top' for x in sels)}]"
    return page.js(f"location.hash = {json.dumps(hash_)}; await until(() => location.hash === {json.dumps(hash_)} && ({ready}), 30000);"
                   f" const a = {tops}; await new Promise(r => setTimeout(r, 1500)); return [a, {tops}]")


# F19 (page part). Nothing moves after it is drawn: the Agent profiles overview (its tabs, its
# rows and the setup buttons with the notice above them) and a custom agent's editor (its tools
# and its models).
def test_the_pages_do_not_move_after_they_are_drawn(journey, tmp_path):
    from harness.catalog import custom
    from tests.support.browser import Page

    a = custom.create({"name": "Steady agent", "template": "builder"})
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/#workflows")
        page.js("await until(() => document.getElementById('workflow-create'), 30000); return 1")
        overview = _still(page, "#agent-profiles", "document.getElementById('agents-tab-builtin')",
                          ("#defaults-apply", "#agents-tab-builtin", "#aprow-builder"))
        editor = _still(page, f"#agent-profiles/{a.id}", f"document.getElementById('agent-{a.id}-cap-read_files')",
                        (f"#agent-{a.id}-cap-read_files", f"#pick-{a.id}-0", f"#aprof-save-{a.id}"))
        assert not page.errors, page.errors
    finally:
        page.close()

    for got in (overview, editor):
        assert got[0] == got[1] and None not in got[0], got


# The switch above the Workflows list: Built-in workflows keeps its search and categories, My
# workflows hides the category list and says it is empty, the search words stay across the
# switch, and the arrow keys move between the two tabs.
def test_built_in_and_my_workflows_keep_search(journey, tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#workflows")
        page.js("await until(() => document.getElementById('wf-tab-mine')"
                " && document.querySelectorAll('[data-part=workflow-card]').length, 30000); return 1")
        cards = page.js("return document.querySelectorAll('[data-part=workflow-card]').length")
        _set(page, "#workflow-search", "research")
        built = page.js("""return {shown: [...document.querySelectorAll('[data-part=workflow-card]')].filter(c => !c.hidden).length,
            status: document.getElementById('workflow-filter-status').textContent,
            selected: document.getElementById('wf-tab-builtin').getAttribute('aria-selected')}""")
        _fits(page, "workflows-builtin", ("#workflow-create", "#wf-tab-mine"))
        page.click("#wf-tab-mine")
        mine = page.js("""await until(() => document.getElementById('my-workflows-empty'), 30000);
            return {builtin: !document.getElementById('workflow-cards').hidden,
                    search: document.getElementById('workflow-search').value,
                    empty: document.getElementById('my-workflows-empty').textContent}""")
        _fits(page, "workflows-mine-empty", ("#workflow-create", "#workflow-import"))
        # The arrow keys move between the tabs and the focus follows.
        keys = page.js("""const t = document.getElementById('wf-tab-mine'); t.focus();
            t.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowLeft', bubbles: true}));
            return [document.activeElement.id, document.getElementById('wf-tab-builtin').getAttribute('aria-selected')]""")
        back = page.js("""return {search: document.getElementById('workflow-search').value,
            shown: [...document.querySelectorAll('[data-part=workflow-card]')].filter(c => !c.hidden).length}""")
        # Create workflow opens a new conversation with Designer.
        page.click("#workflow-create")
        made = page.js("""await until(() => document.getElementById('new-designer'), 30000);
            return {hash: location.hash, said: document.getElementById('new-designer').innerText,
                    placeholder: document.getElementById('input').placeholder,
                    focused: document.activeElement.id}""")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert built["selected"] == "true", built
    assert 0 < built["shown"] < cards, (built, cards)
    assert mine == {"builtin": False, "search": "research",
                    "empty": "You have no workflows yet. Create one with Designer, or import a file."}, mine
    assert keys == ["wf-tab-builtin", "true"], keys
    assert back == {"search": "research", "shown": built["shown"]}, back
    assert made["hash"] == "" and made["focused"] == "input", made
    assert "Designer · New workflow" in made["said"] and "Haskap checks every proposal" in made["said"], made
    assert made["placeholder"] == "Describe the workflow you want…", made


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


# The agent editor lists the tools in the catalogue's groups (Read, Change, Run, Web, Project,
# See, Documents, CAD in that order), every capability once with the catalogue's one-line summary
# (said once on the page) and what else it needs (Read files said once for all): one Web
# access switch and a separate Network in commands switch under Run, both off for a new agent.
# Turning Network in commands on turns Run commands and Read files on too and says so, and leaves
# Web access off; the editor fits at each size.
def test_the_agent_editor_groups_tools_with_web_access_and_network_apart(journey, tmp_path):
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
                 text: document.getElementById('agent-profile-{a.id}').innerText,
                 also: document.getElementById('{pre}-tools-also').textContent}}"""
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{a.id}")
        page.js(f"await until(() => document.getElementById('{pre}-cap-network_commands'), 30000); return 1")
        before = page.js(read)
        page.click(f"#{pre}-cap-network_commands")
        after = page.js(read)
        _fits(page, "agent-tools-groups", (f"#{pre}-cap-web_access", f"#{pre}-cap-network_commands"),
              focus=f"#{pre}-tools-h")
        assert not page.errors, page.errors
    finally:
        page.close()

    rank = {g: i for i, g in enumerate(CAPABILITY_GROUPS)}
    assert before["groups"] == sorted(before["groups"], key=rank.__getitem__), before
    assert before["groups"][:4] == ["Read", "Change", "Run", "Web"], before
    lines = {cid: (on, summary) for cid, on, summary, _ in before["lines"]}
    assert not {"web_search", "read_web_pages"} & set(lines), lines
    # attack_app belongs to the Security testing context only: it is never a general selectable
    # tool in the ordinary agent editor, though it stays a valid capability.
    assert "attack_app" not in lines and "attack_app" in CAPABILITIES_SELECTABLE, lines
    for cid in ("web_access", "network_commands"):
        assert lines[cid] == ("false", CAPABILITIES_SELECTABLE[cid].summary), lines
    assert all(s and "\n" not in s for _, s in lines.values()), lines
    # Every capability of the catalogue once, in its group and order, Documents and the dev tools
    # included, each with the catalogue's own line, said once on the page.
    catalogue = capability_catalogue()
    assert [x[0] for x in before["lines"]] == [c["id"] for c in catalogue], before["lines"]
    assert before["groups"] == list(dict.fromkeys(c["group"] for c in catalogue)), before
    assert {"Documents", "CAD"} <= set(before["groups"]), before
    assert {"read_documents", "query_data", "make_charts", "code_search", "git_history",
            "run_tests"} <= set(lines), lines
    for c in catalogue:
        assert lines[c["id"]][1] == c["summary"] and before["text"].count(c["summary"]) == 1, c
    # What a tool needs, once: on its own line, except Read files, said once under the heading.
    needs = {cid: need for cid, _, _, need in before["lines"] if need}
    assert needs == {"network_commands": " Needs Run commands.", "make_charts": " Needs Edit files.",
                     "browser": " Needs See images.", "cad_view": " Needs See images."}, needs
    assert before["shared"] == ["Tools that use its files need Read files. Turning a tool on turns on what it needs."], before
    assert before["text"].count("Needs Read files") == 0, before["text"]
    on = {cid for cid, state, _, _ in after["lines"] if state == "true"}
    assert {"network_commands", "run_commands", "read_files"} <= on and "web_access" not in on, on
    assert after["also"] == "Run commands is on too: Network in commands needs it.", after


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


# Deleting a custom agent and a custom workflow mirrors deleting a conversation (page/trash.js):
# the ⋯ menu's Delete is a destructive (danger) item set off by a rule above it, and it opens the
# same confirm sheet — marked delete-dialog, with a filled-red "primary danger" Delete — whose
# Delete removes the saved record and refreshes the list. Only these custom (user-saved) records
# get the control; built-in agents and workflows do not.
def test_deleting_a_custom_agent_and_workflow_matches_deleting_a_conversation(journey, tmp_path):
    from harness.catalog import custom
    from harness.workflow import custom_workflows as cw
    from tests.support.browser import Page

    agent = custom.create({"name": "Throwaway agent", "template": "builder",
                           "description": "Made to be deleted from the UI."})
    cfg = journey["state"]._workflow_config()
    wid = cw.create({"name": "Throwaway workflow", "stages": [
        {"workflow": "prepare"}, {"workflow": "implement"}, {"workflow": "independent-review"}]},
        config=cfg, config_path=journey["state"].config_path).id
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#agent-profiles/{agent.id}")
        # The custom agent's editor ⋯ menu: Delete is a danger item with a rule above it.
        page.js(f"(await until(() => document.getElementById('aprof-more-{agent.id}'), 30000)).click();"
                " await until(() => document.getElementById('agent-menu-delete')); return 1")
        agent_menu = page.js("""const d = document.getElementById('agent-menu-delete');
            return {danger: d.classList.contains('danger'),
                    sep: (d.closest('li').previousElementSibling || {}).getAttribute
                         && d.closest('li').previousElementSibling.getAttribute('role') === 'separator'}""")
        # A built-in agent has only Duplicate, no ⋯ menu with Delete.
        builtin = page.js("""document.querySelectorAll('.popover').forEach(x => x.remove());
            location.hash = '#agent-profiles/builder';
            await until(() => document.getElementById('aprof-duplicate-builder'), 30000);
            return {hasMore: !!document.getElementById('aprof-more-builder'),
                    hasDelete: !!document.getElementById('agent-menu-delete')}""")
        # Open the agent's delete confirm: the conversation-delete sheet (delete-dialog, primary danger).
        page.js(f"location.hash = '#agent-profiles/{agent.id}';"
                f" (await until(() => document.getElementById('aprof-more-{agent.id}'), 30000)).click();"
                " (await until(() => document.getElementById('agent-menu-delete'))).click();"
                " await until(() => document.querySelector('[data-part=delete-dialog]')); return 1")
        agent_dialog = page.js("""const c = document.getElementById('custom-delete-confirm');
            return {part: !!document.querySelector('[data-part=delete-dialog]'),
                    title: document.querySelector('[data-part=delete-dialog] .sheet h3').textContent,
                    confirm: c.className, label: c.textContent}""")
        _fits(page, "delete-custom-agent", ("#custom-delete-confirm", "#custom-delete-cancel"))
        page.click("#custom-delete-confirm")
        # Delete refreshes the list: the editor gives way to My agents, now empty, without its row.
        page.js(f"await until(() => location.hash === '#agent-profiles'"
                f" && document.getElementById('my-agents-empty') && !document.getElementById('my-agents-empty').hidden"
                f" && !document.getElementById('aprow-{agent.id}'), 30000); return 1")
        agent_gone = custom.get(agent.id) is None
        # The custom workflow's card ⋯ menu, by the same treatment.
        _at(page, "#workflows", "document.getElementById('wf-tab-mine')")
        page.js("if (document.getElementById('wf-tab-mine').getAttribute('aria-selected') !== 'true') document.getElementById('wf-tab-mine').click();"
                f" (await until(() => document.getElementById('mywf-more-{wid}'), 30000)).click();"
                " await until(() => document.getElementById('mywf-menu-delete')); return 1")
        wf_menu = page.js("""const d = document.getElementById('mywf-menu-delete');
            return {danger: d.classList.contains('danger'),
                    sep: d.closest('li').previousElementSibling
                         && d.closest('li').previousElementSibling.getAttribute('role') === 'separator'}""")
        page.js("document.getElementById('mywf-menu-delete').click();"
                " await until(() => document.querySelector('[data-part=delete-dialog]')); return 1")
        wf_dialog = page.js("""const c = document.getElementById('custom-delete-confirm');
            return {part: !!document.querySelector('[data-part=delete-dialog]'),
                    title: document.querySelector('[data-part=delete-dialog] .sheet h3').textContent,
                    confirm: c.className}""")
        _fits(page, "delete-custom-workflow", ("#custom-delete-confirm", "#custom-delete-cancel"))
        page.click("#custom-delete-confirm")
        page.js(f"await until(() => !document.getElementById('mywf-{wid}') && document.getElementById('my-workflows-empty'), 30000); return 1")
        wf_gone = cw.get(wid) is None
        assert not page.errors, page.errors
    finally:
        page.close()

    assert agent_menu == {"danger": True, "sep": True}, agent_menu
    assert not builtin["hasMore"] and not builtin["hasDelete"], builtin
    assert agent_dialog["part"] and agent_dialog["title"] == "Delete this agent?", agent_dialog
    assert "primary" in agent_dialog["confirm"] and "danger" in agent_dialog["confirm"], agent_dialog
    assert agent_dialog["label"] == "Delete", agent_dialog
    assert agent_gone
    assert wf_menu == {"danger": True, "sep": True}, wf_menu
    assert wf_dialog["part"] and wf_dialog["title"] == "Delete this workflow?", wf_dialog
    assert "primary" in wf_dialog["confirm"] and "danger" in wf_dialog["confirm"], wf_dialog
    assert wf_gone
