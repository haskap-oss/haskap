# tests/ui/test_custom_ui.py
# Purpose: Checks in Chrome the parts of Agents and workflows for the person's own agents: New
#   agent made through Haskap and saved (its View agent opened from the conversation), and which
#   of a custom agent's saved models the server says is skipped.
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

from harness.runtime import confine, sandbox, toolchains
from tests.support import signin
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
# The node that checks the two page parts: the pinned one where ./setup.sh installed it
# (toolchains.node(), which follows HASKAP_TOOLCHAINS, so a worktree finds its checkout's), else
# one on PATH.
_PINNED_NODE = toolchains.node()
NODE = str(_PINNED_NODE["bin"] / "node") if _PINNED_NODE else "node"


# Waits until `ready` (a JS expression) holds after setting the address to hash_.
def _at(page, hash_: str, ready: str) -> None:
    page.js(f"location.hash = {json.dumps(hash_)};"
            f" await until(() => location.hash.startsWith({json.dumps(hash_)}) && ({ready}), 30000);"
            " await new Promise(r => setTimeout(r, 250)); return 1", timeout=60)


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


# Where the controls `sels` are (their top edges) once `ready` holds after setting the address to
# hash_, and again 1.5 s later (late answers have come by then): [first, later].
def _still(page, hash_: str, ready: str, sels: tuple[str, ...]) -> list:
    tops = f"[{', '.join(f'(document.querySelector({json.dumps(x)}) || {{getBoundingClientRect: () => ({{top: null}})}}).getBoundingClientRect().top' for x in sels)}]"
    return page.js(f"location.hash = {json.dumps(hash_)}; await until(() => location.hash === {json.dumps(hash_)} && ({ready}), 30000);"
                   f" const a = {tops}; await new Promise(r => setTimeout(r, 1500)); return [a, {tops}]")


# An agent whose saved models are a GLM Coding Plan model then an Anthropic model: once See
# images is on (its record saved), the server says once that the GLM model cannot read images
# and is skipped when the agent runs (chain_notes, GET /api/custom/agents); without it, nothing.
# With the Anthropic backup removed (the store), it says too that none of its models reads
# images. (The editor that showed these notes is gone.)
def test_the_server_says_which_saved_model_is_skipped_once_see_images_is_on(journey):
    from harness.catalog import custom
    from harness.runtime import agent_profiles as ap
    from harness.workflow import agents
    from tests.planning.test_agent_profiles_ui import call
    from tests.support.journeys import CLAUDE_API, GLM_PLAN

    a = custom.create({"name": "Screen checker", "template": "reviewer-security",
                       "description": "Checks what the change looks like."})
    ap.save(a.id, GLM_PLAN, [CLAUDE_API], rts=agents.static_routes())

    def notes():
        rows = call(journey, "GET", "/api/custom/agents")[1]["agents"]
        return next(x for x in rows if x["id"] == a.id).get("chain_notes") or []

    before = notes()
    custom.update(a.id, {"capabilities": sorted({*a.capabilities, "see_images"})})
    saved = notes()
    ap.save(a.id, GLM_PLAN, [], rts=agents.static_routes())
    alone = notes()
    skipped = "GLM-5.3 (Coding Plan) cannot read images; it is skipped when Screen checker runs."
    assert before == [], before
    assert saved == [skipped], saved
    assert alone == [skipped, "None of Screen checker's models reads images, so it cannot run. Add one in Agents."], alone


# New agent (the split button's main part on Agents and workflows) opens a new conversation with
# Haskap for making an agent (the composer says so); the description sent there starts it with
# that intent, Haskap (a scripted host session) proposes the agent, which is shown with its tools,
# and Save agent saves it as one of the person's agents, linked from the conversation. No form to
# fill in; Import is in the ▾ beside New agent.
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
        page.js("await until(() => document.getElementById('agents-new-main'), 30000); return 1")
        page.click("#agents-new-more")
        bar = page.js("""const b = document.getElementById('agents-new-main');
            return [b.textContent, !!document.querySelector('[data-part=agents-menu] [data-action=import]'),
                    !!document.getElementById('agent-create-form')]""")
        page.press("Escape")
        page.click("#agents-new-main")
        said = page.js("""await until(() => view.kind === 'none' && /Describe the agent/.test(document.getElementById('input').placeholder), 15000);
            return [document.getElementById('input').placeholder, (document.querySelector('[data-part=new-agent-hint]') || {}).textContent || '']""")
        page.js("""const box = document.getElementById('input'); box.value = 'An agent that writes our changelog';
            box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-agent] #np-save-agent'), 30000); return 1""")
        card = page.js("return document.querySelector('[data-part=np-agent]').innerText")
        page.click("#np-save-agent")
        page.js("await until(() => document.querySelector('[data-part=np-agent-open]'), 30000); return 1")
        page.click("[data-part=np-agent-open]")
        # Its View agent on Agents and workflows.
        opened = page.js("""await until(() => location.hash === '#agent-profiles'
              && document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 15000);
            return document.querySelector('.modal.aw-doc .aw-pop-head h3').innerText""")
        assert not page.errors, page.errors
    finally:
        page.close()

    assert bar == ["New agent", True, False], bar
    assert said[0].startswith("Describe the agent you want") and "Haskap makes it" in said[1], said
    assert "Changelog writer" in card and "Read git history" in card and "Save agent" in card, card
    first = made[0].texts[0]
    assert "they want an agent of their own" in first and "An agent that writes our changelog" in first
    [saved] = custom.listing()["agents"].values()
    assert opened == saved.name, opened
    assert (saved.name, saved.purpose, set(saved.capabilities)) == (
        proposal["name"], proposal["purpose"], set(proposal["capabilities"]))


# Edit with Haskap in an agent of the person's View agent opens a new conversation for changing
# it (the composer names it), sent with the agent; Haskap (a scripted session) is told the agent
# as saved and proposes the changes, shown as Proposed changes with its limits kept; Save agent
# saves them as version 2 of the same agent, and the conversation links to its View agent.
def test_edit_with_haskap_changes_an_agent_as_a_new_version(journey, tmp_path, monkeypatch):
    from harness.catalog import custom
    from harness.haskap_agents import hosting
    from harness.subscription import broker
    from harness.ui import plan_runs
    from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
    from tests.support.browser import Page

    mine = custom.create({"name": "Changelog writer", "template": "builder",
                          "description": "Writes the changelog.", "purpose": "Writes the changelog entry.",
                          "instructions": "Group changes by kind.", "capabilities": ["read_files", "git_history"],
                          "limits": {"requests_per_call": 4, "timeout_minutes": None}})
    proposal = {"name": "Changelog writer", "description": "Writes the changelog and release notes.",
                "purpose": "Writes the changelog entry and the release notes.",
                "instructions": "Group changes by kind. Never invent a change.",
                "capabilities": ["read_files", "git_history"]}
    op, made = opener([[("call", "propose_agent", proposal), ("text", "Here are the changes.")]])
    monkeypatch.setattr(broker, "session", op)
    monkeypatch.setattr(hosting, "connected_refs", lambda prefer="", **_kw: [CLAUDE])
    monkeypatch.setattr(plan_runs, "catalog_connection", lambda selected: {"connection": CLAUDE, "why": ""})
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, "/#agent-profiles")
        page.js(f"""(await until(() => document.querySelector('#agent-card-{mine.id} [data-part=view-agent]'), 30000)).click();
            await until(() => document.getElementById('agent-edit'), 10000); return 1""")
        acts = page.js("return [...document.querySelectorAll('.modal.aw-doc [data-part=agent-actions] button')].map(b => b.innerText)")
        page.click("#agent-edit")
        said = page.js("""await until(() => view.kind === 'none' && /Say what to change/.test(document.getElementById('input').placeholder), 15000);
            return [document.getElementById('input').placeholder, (document.querySelector('[data-part=new-agent-hint]') || {}).textContent || '']""")
        page.js("""const box = document.getElementById('input'); box.value = 'Also write the release notes';
            box.dispatchEvent(new Event('input')); document.getElementById('send').click();
            await until(() => document.querySelector('[data-part=np-agent] #np-save-agent'), 30000); return 1""")
        card = page.js("return document.querySelector('[data-part=np-agent]').innerText")
        page.click("#np-save-agent")
        saved = page.js("return (await until(() => document.querySelector('[data-part=np-agent-open]'), 30000)).parentElement.innerText")
        page.click("[data-part=np-agent-open]")
        opened = page.js("""await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 15000);
            return document.querySelector('.modal.aw-doc [data-part=agent-by]').innerText""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert acts == ["Edit with Haskap", "Duplicate", "Export", "Delete"], acts
    assert said[0].startswith("Say what to change in Changelog writer") and "new version" in said[1], said
    first = made[0].texts[0]
    assert "Edit with Haskap on an agent of their own" in first and "Name: Changelog writer" in first, first
    assert card.startswith("Proposed changes: Changelog writer") and "Limits are kept as they are." in card, card
    assert "Saved as version 2." in saved, saved
    assert opened.endswith("· version 2"), opened
    [now] = custom.listing()["agents"].values()
    assert now.id == mine.id and now.version == 2 and now.instructions == proposal["instructions"]
    assert now.limits.requests_per_call == 4, "its limits kept"
