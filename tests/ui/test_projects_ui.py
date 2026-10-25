# tests/ui/test_projects_ui.py
# Purpose: Checks in Chrome the sidebar's Projects, search, rename and move, a project kept
#   collapsed across a reload, deleting a project, "Related to" links, and the sidebar at phone
#   size (390x844).
# Used by: pytest (scripts/run_tests.py collects it).
# The real UI on the stand-ins (the journey fixture); every conversation is a synthetic
# Task Planner session saved in the test's own tickets folder about an empty git folder whose
# origin names a GitHub repository (nothing is fetched). No model is asked anything.
# HASKAP_TEST_SHOTS names a directory for screenshots (projects/).

from __future__ import annotations

import json
import time

import pytest

from harness.decide import conversations as conv
from tests.support import phone_layout, signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_projects import _checkout, _session

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("projects")


# Takes a screenshot named name when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        time.sleep(0.4)
        page.shot(SHOTS / f"{name}.png")


# Returns: The sidebar as data: each project's name, collapsed state and member titles, the
#   Ungrouped titles and the search count line.
def _side(page):
    return page.js("""const q = (s, r) => [...(r || document).querySelectorAll(s)];
      return {projects: q('[data-part=project]').map(p => ({name: p.querySelector('.proj-name').innerText,
          open: p.querySelector('[data-part=project-toggle]').getAttribute('aria-expanded') === 'true',
          rows: q('a.conv .l', p).map(x => x.innerText)})),
        all: q('#list a.conv .l').map(x => x.innerText),
        count: (document.querySelector('[data-part=search-count]') || {}).innerText || ''}""")


# Asserts that the open phone sidebar fits: nothing scrolls the page sideways or sits past the
# screen's edge (tests/support/phone_layout.py), and every control in the sidebar, required ones
# included, can be scrolled to and tapped at its middle. The page behind the open sidebar is not
# asked to be reachable.
def _side_fits(page, where: str, required: tuple[str, ...]) -> None:
    phone_layout.settle(page)
    got = phone_layout.problems(page)
    assert got["page"] <= 1 and not got["past"] and not got["wide"], (where, got)
    bad = page.js("""const side = document.getElementById('side'), W = innerWidth, H = innerHeight, out = [];
      const req = __REQUIRED__.map(s => side.querySelector(s));
      if (req.some(e => !e)) return ['missing required control'];
      for (const e of [...side.querySelectorAll('button, a[href], input, [role=button]'), ...req]) {
        if (!e.getClientRects().length) continue;
        e.scrollIntoView({block: 'center', behavior: 'instant'});
        const r = e.getClientRects()[0], x = r.left + Math.min(r.width, W) / 2, y = r.top + r.height / 2;
        const hit = document.elementFromPoint(x, y);
        if (x < 0 || x > W || y < 0 || y > H || !hit || !(hit === e || e.contains(hit)))
          out.push((e.id || e.className || e.tagName) + ' ' + (e.innerText || e.getAttribute('aria-label') || '').slice(0, 30));
      }
      return out""".replace("__REQUIRED__", json.dumps(list(required))))
    assert not bad, (where, bad)


# Types text into the sidebar search as a person does and waits for the list to redraw.
def _search(page, text: str) -> None:
    page.js(f"""const i = document.getElementById('side-search'); i.focus(); i.value = {json.dumps(text)};
      i.dispatchEvent(new Event('input')); await new Promise(r => setTimeout(r, 150)); return 1""")


# Opens the ⋯ menu of the project named name and checks that the whole menu is inside the window
# and that its items start at one left edge (a menu of a sidebar row once opened past the window's
# left edge). Closes it again with Escape. Returns the menu's rectangle.
def _project_menu_inside(page, name: str) -> dict:
    page.click(f'[data-part=project][aria-label="Project {name}"] [data-part=project-menu]')
    got = page.js("""const pop = await until(() => document.querySelector('.popover.menu-pop'), 10000);
      await new Promise(r => setTimeout(r, 50));
      const r = pop.getBoundingClientRect();
      const lefts = [...pop.querySelectorAll('.menu-item')].map(b => Math.round(b.getBoundingClientRect().left));
      return {left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: innerWidth, h: innerHeight, lefts}""")
    assert got["left"] >= 0 and got["top"] >= 0, got
    assert got["right"] <= got["w"] and got["bottom"] <= got["h"], got
    assert len(got["lefts"]) == 4 and len(set(got["lefts"])) == 1, got
    _shot(page, f"project-menu-{got['w']}")
    page.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); return 1")
    page.js("await until(() => !document.querySelector('.popover'), 10000); return 1")
    return got


# Four conversations in a GitHub repository (two clones of it), a local folder and a folder that
# is gone, and a clarification of the first: the sidebar shows the repository's project and the
# folder's project with their conversations and the gone one as Ungrouped; search finds projects
# by name and conversations by title; a rename and a move are kept; a collapsed project stays collapsed after
# a reload; deleting a project moves its conversations to Ungrouped; the clarification says
# "Related to" the original with a link, and the original links back. At 390x844 the sidebar with
# its Projects and search fits the screen.
def test_projects_search_rename_move_and_related_links_in_the_sidebar(journey, tmp_path):
    state = journey["state"]
    one = _checkout(tmp_path / "w" / "textstats", "https://github.com/octo/textstats.git")
    two = _checkout(tmp_path / "w" / "textstats-copy", "git@github.com:Octo/TextStats.git")
    docs = _checkout(tmp_path / "w" / "docs-site")
    # Titled from each person's request (harness.ui.run_naming), not from its ticket's headline.
    orig = _session(state, "spec-ui-ts1", "Please implement text statistics. Words and lines.", one,
                    ticket="Text stats")
    _session(state, "spec-ui-ts2", "Add a word histogram.", two, ticket="A histogram of words")
    _session(state, "spec-ui-docs", "Rewrite the install guide. It is old.", docs,
             ticket="Install guide")
    odd = _session(state, "spec-ui-odd", "Try a quick idea", tmp_path / "w" / "gone")
    clar = _session(state, "spec-ui-clar", "I do not like it", tmp_path / "w" / "gone2")
    conv.relate(state.tickets_root, clar, relation="clarification", of_kind="session",
                of_id=orig)
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        signin.open_signed_in(page, journey, "/")
        page.js("await until(() => document.querySelectorAll('[data-part=project]').length === 2, 30000); return 1")
        side = _side(page)
        by = {p["name"]: p for p in side["projects"]}
        assert set(by) == {"textstats", "docs-site"}, side
        # The clarification is listed under the conversation it is about.
        assert sorted(by["textstats"]["rows"]) == sorted(
            ["Implement text statistics", "Add a word histogram", "Clarification"])
        assert by["docs-site"]["rows"] == ["Rewrite the install guide"]
        assert page.js("return document.querySelector('[data-part=ungrouped]').innerText") == "Ungrouped"
        assert "Try a quick idea" in side["all"]
        _shot(page, "desktop-1-sidebar-projects")

        _search(page, "histogram")
        assert _side(page)["all"] == ["Add a word histogram"] and _side(page)["count"] == "1 match"
        # A project's name finds the project and its conversations; a title finds the conversations,
        # each with its project.
        _search(page, "TEXTSTATS")
        assert sorted(_side(page)["all"]) == sorted(["Implement text statistics", "Add a word histogram",
                                                     'Changes to "Implement text statistics"']), _side(page)
        assert page.js(
            "return [...document.querySelectorAll('[data-part=search-project] .proj-name')].map(x => x.innerText)") == ["textstats"]
        _search(page, "text statistics")
        assert len(_side(page)["all"]) == 2, _side(page)
        assert page.js("return document.querySelector('#list a.conv .m').innerText").startswith("textstats · ")
        _shot(page, "desktop-2-search")
        _search(page, "")

        # The clarification: Related to the original, which links back.
        page.click(f'#list a.conv[href="#session/{clar}"]')
        page.js("await until(() => document.querySelector('[data-part=related-to]'), 30000); return 1")
        rel = page.js("return document.querySelector('[data-part=related-to]').innerText")
        assert rel == "Related to: Implement text statistics", rel
        assert page.js("return document.getElementById('title').innerText") == 'Changes to "Implement text statistics"'
        _shot(page, "desktop-3-related-to")
        page.click("[data-part=related-to] a")
        page.js(f"await until(() => view.id === '{orig}' && document.querySelector('[data-part=related-to]'), 30000); return 1")
        back = page.js("return document.querySelector('[data-part=related-to]').innerText")
        assert back == 'Clarification: Changes to "Implement text statistics"', back
        assert "spec-" not in page.js("return document.querySelector('.hdr').innerText")

        # Rename and move from the conversation's own menu.
        page.click(f'#list a.conv[href="#session/{odd}"]')
        page.js(f"await until(() => view.id === '{odd}' && document.getElementById('conv-details'), 30000); return 1")
        page.click("#conv-details")
        page.click("#menu-rename")
        page.js("const i = await until(() => document.getElementById('proj-ask'), 10000); i.value = 'Quick idea'; return 1")
        page.click("[data-part=proj-save]")
        page.js("await until(() => [...document.querySelectorAll('#list a.conv .l')].some(x => x.innerText === 'Quick idea'), 30000); return 1")
        assert page.js("return document.getElementById('title').innerText") == "Quick idea"
        page.click("#conv-details")
        page.click("#menu-move")
        page.js("""const r = await until(() => [...document.querySelectorAll('input[name=proj-choice]')]
            .find(x => x.parentElement.innerText.trim() === 'docs-site'), 10000); r.click(); return 1""")
        page.click("[data-part=proj-move]")
        page.js("""await until(() => [...document.querySelectorAll('[data-part=project]')].some(p =>
            p.querySelector('.proj-name').innerText === 'docs-site' && p.innerText.includes('Quick idea')), 30000); return 1""")
        assert conv.get(state.tickets_root, odd)["project_source"] == "manual"

        # A new project, and a collapsed project kept across a reload.
        page.click("#project-new")
        page.js("const i = await until(() => document.getElementById('proj-ask'), 10000); i.value = 'Ideas'; return 1")
        page.click("[data-part=proj-save]")
        page.js("await until(() => document.querySelectorAll('[data-part=project]').length === 3, 30000); return 1")
        page.click('[data-part=project][aria-label="Project textstats"] [data-part=project-toggle]')
        page.js("await until(() => document.querySelector('[aria-label=\"Project textstats\"] [aria-expanded=false]'), 10000); "
                "await new Promise(r => setTimeout(r, 500)); location.reload(); return 1")
        page.js("await until(() => document.querySelectorAll('[data-part=project]').length === 3, 30000); return 1")
        by = {p["name"]: p for p in _side(page)["projects"]}
        assert by["textstats"]["open"] is False and by["textstats"]["rows"] == [] and by["Ideas"]["rows"] == []

        # Deleting a project keeps its conversations, in Ungrouped.
        page.click('[data-part=project][aria-label="Project docs-site"] [data-part=project-menu]')
        page.click("#project-delete")
        said = page.js("return (await until(() => document.querySelector('.modal [data-part=dialog-body]'), 10000)).innerText")
        assert "Its 2 conversations move to Ungrouped. No conversation is deleted." in said, said
        page.click("[data-part=project-delete-confirm]")
        page.js("await until(() => document.querySelectorAll('[data-part=project]').length === 2, 30000); return 1")
        side = _side(page)
        assert {"Quick idea", "Rewrite the install guide"} <= set(side["all"]), side
        assert not page.errors, page.errors

        # A project's ⋯ menu opens inside the window, at desktop and in a narrow window.
        _project_menu_inside(page, "textstats")
        page.size(630, 570)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")
        if page.js("return !document.body.classList.contains('nav-open') && "
                   "getComputedStyle(document.getElementById('menu')).display !== 'none'"):
            page.click("#menu")
            page.js("await until(() => document.body.classList.contains('nav-open'), 10000); return 1")
        _project_menu_inside(page, "textstats")
        # The open list covers the header's menu button: its own close button closes it.
        if page.js("return document.body.classList.contains('nav-open')"):
            page.click("#closeNav")
            page.js("await until(() => !document.body.classList.contains('nav-open'), 10000); return 1")
        page.size(1440, 900)
        page.js("await new Promise(r => setTimeout(r, 300)); return 1")

        # At phone size: the sidebar, with its Projects and search, fits and can be used (once the
        # short confirmation of the deletion has gone).
        page.js("await until(() => !document.querySelector('#toasts [data-part=project-toast]'), 15000); return 1")
        page.size(*phone_layout.PHONE)
        phone_layout.settle(page)
        page.click("#menu")
        page.js("await until(() => document.body.classList.contains('nav-open'), 10000); return 1")
        _project_menu_inside(page, "textstats")
        _side_fits(page, "sidebar with projects", ("#side-search", "#project-new",
                                                    "[data-part=project-toggle]"))
        _shot(page, "phone-1-sidebar-projects")
        _search(page, "histogram")
        assert _side(page)["all"] == ["Add a word histogram"]
        _side_fits(page, "sidebar search", ("#side-search",))
        _shot(page, "phone-2-search")
        # Its project is collapsed: found by search.
        _search(page, "changes to")
        page.click(f'#list a.conv[href="#session/{clar}"]')
        page.js("await until(() => document.querySelector('[data-part=related-to]'), 30000); return 1")
        phone_layout.assert_fits(page, "related conversation")
        _shot(page, "phone-3-related-to")
        assert not page.errors, page.errors
    finally:
        page.close()
