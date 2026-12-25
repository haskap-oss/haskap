# tests/ui/test_workflow_manage_ui.py
# Purpose: Checks Rename and Delete of a saved or imported workflow on the real page, in Chrome at
#   a desktop's width and a phone's (390 px), as an agent's are (page/myagents.js
#   awRenameWorkflow, awDeleteWorkflow): View workflow's quiet footer holds Rename and Delete, and
#   the card's ⋯ holds Rename workflow and Delete workflow (after Run before merging…:
#   tests/ui/test_before_merge_ui.py). Rename asks in a pop-up; a name that
#   is not one a new workflow could have is refused there, in plain words; a good one renames the
#   card and the open View workflow. Delete asks first ("Delete this workflow?", Cancel focused),
#   moves it to Trash and offers Undo; an imported workflow is deleted the same way. A plan made
#   from the deleted workflow keeps its own copy: its "From your workflow" line names it without
#   a link and says it was deleted. Trash (Settings, System, Trash) lists the workflows with
#   Restore and Delete permanently (asked first). Nothing scrolls sideways.
# Used by: pytest browser runs. Haskap's turns are the fake host sessions of tests/haskap_agents
#   calling its real tools; nothing reaches a provider. HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "workflow-manage" folder).

from __future__ import annotations

import pytest

from harness.haskap_agents import planner
from harness.record import saved_workflows as sw
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.haskap_agents.test_workflow_recipes import RECIPE, STEPS, USE
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder
from tests.ui.test_plan_graph import OWN
from tests.ui.test_proposed_plan_ui import world  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("workflow-manage")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
WIDE = "return document.documentElement.scrollWidth - innerWidth"


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


# Every entry counts as installed here: what is installed is this computer's, not the test's.
@pytest.fixture
def here(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.entries import install

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    return world


def _workflows(page) -> None:
    page.js("""open('profiles'); await until(() => document.getElementById('aw-tab-workflows'), 30000);
        document.getElementById('aw-tab-workflows').click();
        await until(() => document.querySelector('#aw-workflows [data-part=workflow-card]') || document.querySelector('[data-part=workflows-empty]'), 15000);
        return 1""")


def _cards(page) -> list:
    return page.js("return [...document.querySelectorAll('#aw-workflows [data-part=workflow-card]')].map(c => [c.id.slice('workflow-card-'.length), c.querySelector('h3').innerText])")


# Rename (refused, then done) from View workflow's footer; Delete from the card's ⋯, asked first,
# with Undo; an imported workflow deleted from its View workflow; the plan made from the deleted
# one still shows, its line naming it without a link and saying it was deleted; Trash restores
# the imported one and deletes the saved one permanently, asked first.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_rename_and_delete_a_saved_and_an_imported_workflow(here, tmp_path, size):
    from harness.haskap_agents import workflow_recipes
    from tests.support.browser import Page

    steps = planner.catalog_view.check_plan(STEPS, None)[0]
    rec = sw.save(workflow_recipes.workflow_of_steps(RECIPE["name"], RECIPE["description"], steps),
                  name=RECIPE["name"], description=RECIPE["description"],
                  steps=workflow_recipes.plan_steps(steps), inputs=RECIPE["inputs"])
    imp = sw.add_imported(planner.checked({**OWN, "name": "Imported scan"})[0])
    op, _made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        "id": rec["id"], "inputs": {"What to fix": "The login form rejects valid passwords"}}}),
        ("text", "Here's the plan, from your workflow.")]])
    v = planner.start("Use Build and scan until clean to fix my login bug", CLAUDE, opener=op)
    assert v["from_workflow"]["id"] == rec["id"], v.get("error")
    page = Page(tmp_path / f"chrome-{size}", *SIZES[size])
    try:
        signin.open_signed_in(page, here, "/#agent-profiles")
        _workflows(page)
        assert [c[0] for c in _cards(page)] == [rec["id"], imp["id"]]
        # View workflow's footer: Rename and Delete.
        page.js(f"""document.querySelector('#workflow-card-{rec["id"]} [data-part=view-workflow]').click();
            await until(() => document.getElementById('workflow-rename'), 10000); return 1""")
        foot = page.js("return [...document.querySelectorAll('.modal [data-part=workflow-actions] button')].map(b => b.innerText)")
        page.click("#workflow-rename")
        ask = page.js("""const d = await until(() => document.querySelector('[data-part=workflow-rename-dialog]'), 5000);
            await until(() => document.activeElement.id === 'workflow-rename-input', 2000).catch(() => 0);
            return {title: d.querySelector('h3').innerText, value: document.getElementById('workflow-rename-input').value,
                    focus: document.activeElement.id, buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText)}""")
        page.js("""const i = document.getElementById('workflow-rename-input'); i.value = 'x';
            document.getElementById('workflow-rename-save').click();
            await until(() => document.getElementById('workflow-rename-why').innerText, 5000); return 1""")
        refused = page.js("return document.getElementById('workflow-rename-why').innerText")
        _shot(page, f"rename-refused-{size}.png")
        renamed = page.js("""const i = document.getElementById('workflow-rename-input'); i.value = 'Build and scan, renamed';
            document.getElementById('workflow-rename-save').click();
            await until(() => !document.querySelector('[data-part=workflow-rename-dialog]'), 5000);
            const toast = await until(() => (document.querySelector('[data-part=workflow-rename-toast]') || {}).innerText, 10000);
            await until(() => document.querySelector('#workflow-card-""" + rec["id"] + """ h3').innerText === 'Build and scan, renamed', 10000);
            return {pop: document.querySelector('.modal.aw-pop .aw-pop-head h3').innerText, toast}""")
        page.js("document.querySelector('.modal.aw-pop [data-part=pop-close]').click(); await until(() => !document.querySelector('.modal'), 5000); return 1")
        # The card's ⋯: Rename workflow and Delete workflow among them; Delete asks first.
        page.click(f"#workflow-card-{rec['id']} [data-part=workflow-card-more]")
        menu = page.js("""const m = await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000);
            return [...m.querySelectorAll('[role=menuitem]')].map(b => [b.innerText, b.classList.contains('danger')])""")
        # Scrolling the page under it closes it (it would float away from its card); it opens again.
        scrolled = page.js(f"""await new Promise(r => setTimeout(r, 50));
            document.getElementById('workflow-card-{rec['id']}').parentElement.dispatchEvent(new Event('scroll'));
            await until(() => !document.querySelector('#conv-menu[data-ui-menu=open]'), 3000).catch(() => 0);
            return !document.querySelector('#conv-menu[data-ui-menu=open]')""")
        assert scrolled is True
        page.click(f"#workflow-card-{rec['id']} [data-part=workflow-card-more]")
        page.js("await until(() => document.querySelector('#conv-menu[data-ui-menu=open]'), 5000); return 1")
        page.click("#workflow-menu-delete")
        dialog = page.js("""const d = await until(() => document.querySelector('[data-part=workflow-delete-dialog]'), 5000);
            await until(() => document.activeElement.id === 'workflow-delete-cancel', 2000).catch(() => 0);
            return {title: d.querySelector('h3').innerText, text: d.innerText,
                    buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText), focus: document.activeElement.id}""")
        dialog["wide"] = page.js(WIDE)
        _shot(page, f"delete-dialog-{size}.png")
        page.click("#workflow-delete-confirm")
        gone = page.js(f"""await until(() => !document.getElementById('workflow-card-{rec["id"]}'), 10000);
            const t = await until(() => document.querySelector('[data-part=trash-toast]'), 5000);
            await until(() => document.getElementById('nav-trash').innerText === 'Trash (1)', 10000).catch(() => 0);
            return {{toast: t.innerText, undo: !!document.getElementById('workflow-trash-undo'),
                    trash: document.getElementById('nav-trash').innerText}}""")
        assert sw.get(rec["id"]) is None and sw.in_trash(rec["id"])
        # The imported one, from its View workflow.
        page.js(f"""(await until(() => document.querySelector('#workflow-card-{imp["id"]} [data-part=view-workflow]'), 10000)).click();
            await until(() => document.getElementById('workflow-delete'), 10000); return 1""")
        imp_foot = page.js("return [...document.querySelectorAll('.modal [data-part=workflow-actions] button')].map(b => b.innerText)")
        page.click("#workflow-delete")
        imp_text = page.js("return (await until(() => document.querySelector('[data-part=workflow-delete-dialog]'), 5000)).innerText")
        page.click("#workflow-delete-confirm")
        page.js("""await until(() => !document.querySelector('.modal') && document.querySelector('[data-part=workflows-empty]'), 10000);
            return 1""")
        assert sw.every() == [] and len(sw.trashed()) == 2
        # The plan made from the deleted workflow still shows, its line without a link.
        page.js(f"location.hash = '#planner/{v['id']}'; return 1")
        card = page.js("""await until(() => document.querySelector('#plan-card [data-part=plan-from-workflow]')
              && document.querySelector('#plan-card [data-part=plan-workflow-graph] svg'), 60000);
            const c = document.getElementById('plan-card'), f = c.querySelector('[data-part=plan-from-workflow]');
            c.scrollIntoView({block: 'start'});
            return {from: f.innerText.trim(), deleted: f.dataset.deleted, link: !!f.querySelector('a'),
                    steps: JSON.parse(c.querySelector('[data-part=plan-workflow-graph]').dataset.steps).length,
                    start: !!document.getElementById('plan-start'), wide: document.documentElement.scrollWidth - innerWidth}""",
                       timeout=90)
        _shot(page, f"plan-from-deleted-{size}.png")
        # Trash: Restore the imported one; Delete permanently the saved one, asked first.
        page.js("open('settings', 'system', 'trash'); return 1")
        trash = page.js("""const s = await until(() => document.querySelector('[data-part=trash-workflows]'), 15000);
            return {items: [...s.querySelectorAll('[data-part=trash-workflow]')].map(li => [li.dataset.id, li.innerText]),
                    link: document.getElementById('nav-trash').innerText, wide: document.documentElement.scrollWidth - innerWidth}""")
        _shot(page, f"trash-{size}.png")
        page.click(f"[data-part=trash-workflow][data-id='{imp['id']}'] [data-part=trash-workflow-restore]")
        page.js(f"""await until(() => !document.querySelector("[data-part=trash-workflow][data-id='{imp['id']}']"), 10000); return 1""")
        page.click(f"[data-part=trash-workflow][data-id='{rec['id']}'] [data-part=trash-workflow-purge]")
        purge = page.js("""const d = await until(() => document.querySelector('[data-part=workflow-purge-dialog]'), 5000);
            return {text: d.innerText, buttons: [...d.querySelectorAll('.foot2 button')].map(b => b.innerText)}""")
        page.click("#workflow-purge-confirm")
        page.js("await until(() => !document.querySelector('[data-part=trash-workflows]'), 10000); return 1")
        assert sw.trashed() == [] and [r["id"] for r in sw.every()] == [imp["id"]]
        _workflows(page)
        after = _cards(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert foot == ["Rename", "Delete"] and imp_foot == ["Rename", "Delete"], (foot, imp_foot)
    assert ask == {"title": "Rename workflow", "value": RECIPE["name"],
                   "focus": "workflow-rename-input", "buttons": ["Cancel", "Save"]}, ask
    assert refused == "The name is one line of 2 to 60 characters.", refused
    assert renamed["pop"] == "Build and scan, renamed", renamed
    assert renamed["toast"].startswith("Workflow renamed: Build and scan, renamed."), renamed
    assert menu == [["Run at set times…", False], ["Run before merging…", False], ["Rename workflow", False],
                    ["Delete workflow", True]], menu
    assert dialog["title"] == "Delete this workflow?" and dialog["focus"] == "workflow-delete-cancel"
    assert dialog["buttons"] == ["Cancel", "Delete"], dialog
    assert ("“Build and scan, renamed” moves to Trash. You can restore it from Trash until you "
            "delete it permanently there.") in dialog["text"], dialog["text"]
    assert "The plan made from it keeps its own copy and is not changed." in dialog["text"]
    assert dialog["wide"] <= 1, dialog
    assert gone["toast"].startswith("Moved to Trash: Build and scan, renamed."), gone
    assert gone["undo"] and gone["trash"] == "Trash (1)", gone
    assert "“Imported scan” moves to Trash." in imp_text and "Nothing else changes." in imp_text
    # The plan keeps its own copy, and the name it had when it was made.
    assert card["from"] == ("From your workflow Build and scan until clean. That workflow was "
                            "deleted and is in Trash. This plan keeps its own copy."), card
    assert card["deleted"] == "trash" and not card["link"], card
    assert card["steps"] == 2 and card["start"] and card["wide"] <= 1, card
    assert [i[0] for i in trash["items"]] == [imp["id"], rec["id"]], trash
    assert trash["items"][0][1].startswith("Imported scan") and "Imported workflow" in trash["items"][0][1]
    assert trash["items"][1][1].startswith("Build and scan, renamed") and "Your workflow" in trash["items"][1][1]
    assert trash["link"] == "Trash (2)" and trash["wide"] <= 1, trash
    assert "“Build and scan, renamed” is deleted. You cannot undo this." in purge["text"], purge
    assert "Plans already made from it keep their own copy." in purge["text"]
    assert purge["buttons"] == ["Cancel", "Delete permanently"], purge
    assert after == [[imp["id"], "Imported scan"]], after


# Once the workflow is deleted permanently, the plan made from it says only that it was deleted.
def test_a_plan_from_a_workflow_deleted_permanently_says_so(here, tmp_path):
    from harness.haskap_agents import workflow_recipes
    from tests.support.browser import Page

    steps = planner.catalog_view.check_plan(STEPS, None)[0]
    rec = sw.save(workflow_recipes.workflow_of_steps(RECIPE["name"], RECIPE["description"], steps),
                  name=RECIPE["name"], description=RECIPE["description"],
                  steps=workflow_recipes.plan_steps(steps), inputs=RECIPE["inputs"])
    op, _made = opener([[("call", "propose_task", {**USE, "from_workflow": {
        "id": rec["id"], "inputs": {"What to fix": "The login form rejects valid passwords"}}}),
        ("text", "Here's the plan, from your workflow.")]])
    v = planner.start("Use Build and scan until clean to fix my login bug", CLAUDE, opener=op)
    sw.trash(rec["id"])
    sw.purge(rec["id"])
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        signin.open_signed_in(page, here, f"/#planner/{v['id']}")
        got = page.js("""const f = await until(() => document.querySelector('#plan-card [data-part=plan-from-workflow]'), 60000);
            return {from: f.innerText.trim(), deleted: f.dataset.deleted, link: !!f.querySelector('a')}""",
                      timeout=90)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got == {"from": ("From your workflow Build and scan until clean. That workflow was "
                            "deleted. This plan keeps its own copy."),
                   "deleted": "gone", "link": False}, got
