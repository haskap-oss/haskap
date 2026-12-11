# tests/ui/test_agent_delete_ui.py
# Purpose: Deleting an agent on the real page, as a conversation is deleted: every agent but
#   Haskap has Delete (its card's ⋯, as a conversation's row has it, and View agent's footer);
#   it asks first ("Delete this agent?"), moves the agent to Trash and offers Undo; Trash
#   (Settings, System, Trash) lists it under Agents with Restore (and Delete permanently for an
#   agent of the person's, whose dialog first names the saved workflows that use it and says they
#   cannot get it back). A deleted guest leaves the cards and the composer's @ list, and
#   comes back with Restore. Screenshots of the dialog and Trash (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs; no model or provider is contacted.

from __future__ import annotations

import pytest

from harness.catalog import agent_trash, custom
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder

SHOTS = shots_folder("agent-delete")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

CARDS = "return [...document.querySelectorAll('[data-part=agent-card]')].map(c => c.id.slice('agent-card-'.length))"
# The composer's @ list on the start page, as it opens.
MENTIONS = """
open('none'); await until(() => document.getElementById('box').haskapComposer, 15000);
const i = document.getElementById('input'); i.focus(); i.value = '@'; i.selectionStart = i.selectionEnd = 1;
i.dispatchEvent(new Event('input', {bubbles: true}));
await until(() => document.querySelector('[data-part=composer-mentions][data-ui-menu=open] [role=option]'), 10000);
const rows = [...document.querySelectorAll('[data-part=composer-mentions] [role=option] .cmp-mention-name')].map(o => o.innerText);
i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); return rows
"""


def _agents(page):
    page.js("open('profiles'); await until(() => document.getElementById('aw-tab-agents'), 30000);"
            " await new Promise(r => setTimeout(r, 200)); return 1")


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 250)); return 1")
        page.shot(SHOTS / name)


# Haskap has no Delete; the Critic is deleted from its card's ⋯ (asked first), leaves the cards
# and the @ list, comes back with Undo, is deleted again from View agent and restored from
# Trash, where it has no Delete permanently.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_a_guest_is_deleted_undone_and_restored_from_trash(world, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        haskap = page.js("""const c = document.getElementById('agent-card-haskap');
            const r = {more: !!c.querySelector('[data-part=agent-card-more]')};
            c.querySelector('[data-part=view-agent]').click();
            await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
            r.del = !!document.getElementById('agent-delete');
            document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return r""")
        assert haskap == {"more": False, "del": False}, haskap
        assert "Critic" in page.js(MENTIONS)
        _agents(page)
        page.click("#agent-card-critic [data-part=agent-card-more]")
        menu = page.js("""const m = await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000);
            return [...m.querySelectorAll('[role=menuitem]')].map(b => [b.innerText, b.classList.contains('danger')])""")
        assert menu == [["Delete agent", True]], menu
        page.click("#agent-menu-delete")
        dialog = page.js("""const d = await until(() => document.querySelector('[data-part=agent-delete-dialog]'), 5000);
            await until(() => document.activeElement.id === 'agent-delete-cancel', 2000).catch(() => 0);
            return {title: d.querySelector('h3').innerText, text: d.innerText,
              buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText),
              focus: document.activeElement.id}""")
        assert dialog["title"] == "Delete this agent?", dialog
        assert "“Critic” moves to Trash. You can restore it from Trash." in dialog["text"], dialog
        assert "Its catalog entry and Haskap are not changed." in dialog["text"], dialog
        assert dialog["buttons"] == ["Cancel", "Delete"] and dialog["focus"] == "agent-delete-cancel", dialog
        _shot(page, f"delete-dialog-{width}.png")
        page.click("#agent-delete-confirm")
        gone = page.js("""await until(() => !document.getElementById('agent-card-critic'), 10000);
            const t = await until(() => document.querySelector('[data-part=trash-toast]'), 5000);
            return {toast: t.innerText, trash: document.getElementById('nav-trash').innerText}""")
        assert gone["toast"].startswith("Moved to Trash: Critic."), gone
        assert agent_trash.removed_guests() == {"critic"}
        assert "Critic" not in page.js(MENTIONS)
        _agents(page)
        page.js("document.getElementById('agent-trash-undo') && document.getElementById('agent-trash-undo').click(); return 1")
        page.js("await until(() => document.getElementById('agent-card-critic'), 10000); return 1")
        assert agent_trash.removed_guests() == set()
        # From View agent's footer this time, then restored from Trash.
        page.js("""document.querySelector('#agent-card-critic [data-part=view-agent]').click();
            await until(() => document.getElementById('agent-delete'), 10000); return 1""")
        page.click("#agent-delete")
        page.js("await until(() => document.getElementById('agent-delete-confirm'), 5000); return 1")
        page.click("#agent-delete-confirm")
        page.js("await until(() => !document.querySelector('.modal') && !document.getElementById('agent-card-critic'), 10000); return 1")
        page.js("open('settings', 'system', 'trash'); return 1")
        trash = page.js("""const s = await until(() => document.querySelector('[data-part=trash-agents]'), 15000);
            return {items: [...s.querySelectorAll('[data-part=trash-agent]')].map(li => li.innerText),
              purge: !!s.querySelector('[data-part=trash-agent-purge]'),
              link: document.getElementById('nav-trash').innerText,
              overflow: document.documentElement.scrollWidth - innerWidth}""")
        assert len(trash["items"]) == 1 and trash["items"][0].startswith("Critic"), trash
        assert "Built-in agent" in trash["items"][0] and not trash["purge"], trash
        assert trash["link"] == "Trash (1)" and trash["overflow"] <= 1, trash
        _shot(page, f"trash-{width}.png")
        page.click("[data-part=trash-agent-restore]")
        page.js("await until(() => !document.querySelector('[data-part=trash-agents]'), 10000); return 1")
        assert agent_trash.removed_guests() == set()
        assert "Critic" in page.js(MENTIONS)
        _agents(page)
        assert "critic" in page.js(CARDS)
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent of the person's: deleted from View agent, it waits in Trash with its models; Restore
# brings it back; deleted again, Delete permanently (asked first) removes it. A saved workflow
# with a step it does is named in both dialogs; Delete permanently says that workflow cannot get
# it back, and is still allowed.
def test_an_agent_of_the_person_s_is_restored_then_deleted_permanently(world, tmp_path,  # noqa: F811
                                                                       monkeypatch):
    from harness.haskap_agents import catalog_view, planner, workflow_recipes
    from harness.record import saved_workflows
    from tests.planning.test_custom_agents import EXPERIMENTER

    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    steps, why = catalog_view.check_plan([{"saved_agent": "Experiment runner",
                                           "does": "runs the experiment"}])
    assert not why, why
    saved_workflows.save(workflow_recipes.workflow_of_steps("Nightly experiment", "", steps),
                         name="Nightly experiment", steps=workflow_recipes.plan_steps(steps))
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")
        for _ in range(2):
            _agents(page)
            page.js(f"""document.querySelector('#agent-card-{mine.id} [data-part=view-agent]').click();
                await until(() => document.getElementById('agent-delete'), 10000); return 1""")
            acts = page.js("return [...document.querySelectorAll('.modal.aw-doc [data-part=agent-actions] button')].map(b => b.innerText)")
            assert acts == ["View details", "Edit with Haskap", "Duplicate", "Export", "Delete"], acts
            page.click("#agent-delete")
            text = page.js("return (await until(() => document.querySelector('[data-part=agent-delete-dialog]'), 5000)).innerText")
            assert "until you delete it permanently there" in text and "Its saved models are kept with it" in text, text
            assert "The workflow “Nightly experiment” uses it." in text, text
            page.click("#agent-delete-confirm")
            page.js(f"await until(() => !document.getElementById('agent-card-{mine.id}'), 10000); return 1")
            assert custom.get(mine.id) is None
            page.js("open('settings', 'system', 'trash'); return 1")
            item = page.js("""const li = await until(() => document.querySelector('[data-part=trash-agent]'), 15000);
                return {text: li.innerText, purge: !!li.querySelector('[data-part=trash-agent-purge]')}""")
            assert item["text"].startswith("Experiment runner") and item["purge"], item
            if _ == 0:
                page.click("[data-part=trash-agent-restore]")
                page.js("await until(() => !document.querySelector('[data-part=trash-agents]'), 10000); return 1")
                assert custom.get(mine.id).name == "Experiment runner"
        page.click("[data-part=trash-agent-purge]")
        purge = page.js("""const d = await until(() => document.querySelector('[data-part=agent-purge-dialog]'), 5000);
            return {text: d.innerText, used: (d.querySelector('[data-part=agent-purge-used-in]') || {}).innerText || '',
                    buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText)}""")
        assert "“Experiment runner” and its saved models are deleted. You cannot undo this." in purge["text"]
        assert purge["used"] == ("The workflow “Nightly experiment” uses it. Once it is deleted "
                                 "permanently, that workflow cannot get it back: its step stays "
                                 "missing until you make the agent again and ask Haskap to use "
                                 "it, or change the workflow."), purge
        assert purge["buttons"] == ["Cancel", "Delete permanently"], purge
        _shot(page, "purge-warns.png")
        page.click("#agent-purge-confirm")
        page.js("await until(() => !document.querySelector('[data-part=trash-agents]'), 10000); return 1")
        assert agent_trash.items() == [] and custom.get(mine.id) is None
        assert saved_workflows.users_of(mine.id) == ["Nightly experiment"], "the workflow stays"
        assert not page.errors, page.errors
    finally:
        page.close()


# A card's ⋯ menu is drawn where the card was: scrolling the page closes it, so it never floats
# away from its card (as the sidebar's row menus close too).
def test_a_cards_menu_closes_when_the_page_scrolls(world, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1440, height=500)
    try:
        signin.open_signed_in(page, world, "/#agent-profiles")
        page.js("await until(() => document.getElementById('agent-card-critic'), 30000); return 1")
        page.click("#agent-card-critic [data-part=agent-card-more]")
        got = page.js("""await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000);
            await new Promise(r => setTimeout(r, 50));
            let box = document.getElementById('agent-card-critic').parentElement;
            while (box && !(box.scrollHeight > box.clientHeight + 20 && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
            const scroller = box || document.scrollingElement;
            const before = scroller.scrollTop; scroller.scrollBy(0, 200);
            await until(() => !document.querySelector('#conv-menu[data-ui-menu=open]'), 3000).catch(() => 0);
            return {moved: scroller.scrollTop !== before,
                    open: !!document.querySelector('#conv-menu[data-ui-menu=open]'),
                    marked: !!document.querySelector('#agent-card-critic .menu-open, #agent-card-critic.menu-open')}""")
        assert got == {"moved": True, "open": False, "marked": False}, got
    finally:
        page.close()
