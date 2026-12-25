# tests/ui/test_view_agent_model_ui.py
# Purpose: Changing an agent's model on the real page (page/myagents.js awRoster, awOpenAgent):
#   View agent has no Model row: its models, in order, are the one place, and it uses the first. A
#   link that changes Haskap's model opens the list's picker (the composer's own,
#   page/composer_models.js: Search models, a section per plan by its name, the Default tag, no
#   Effort) with the model in use dimmed; what is chosen there goes first, the others after it.
#   Add a model puts one last. An agent of the person's saves its list with its profile. An old
#   #agent-profiles/<id> address opens Agents and workflows, and no page code links to the editor
#   that was there. "Made by" links to the maker's GitHub page. Screenshots of the open menu at
#   1440 and 390, light and dark (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs; no model or provider is contacted (the Claude plan's client is
#   tests/ui/test_model_picker.py's stand-in).

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import plan  # noqa: F401

SHOTS = shots_folder("view-agent-model")
UI = Path(__file__).resolve().parents[2] / "harness" / "ui"

browser = [pytest.mark.browser,
           pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
           pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
           pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# The View agent pop-up of card `id`, opened, and its model menu's state once it has its rows.
VIEW = """
document.querySelector('#agent-card-' + CSS.escape(ID) + ' [data-part=view-agent]').click();
await until(() => document.querySelector('.modal.aw-doc [data-part=agent-doc]'), 10000);
const m = document.querySelector('.modal.aw-doc');
return {model: !!m.querySelector('[data-part=agent-model], [data-part=agent-model-line], #agent-change-model'),
  rows: [...m.querySelectorAll('[data-part=agent-roster-row]')].map(r => r.dataset.ref),
  by: (m.querySelector('[data-part=agent-by] a') || {}).href || '',
  target: (m.querySelector('[data-part=agent-by] a') || {}).target || '',
  rel: (m.querySelector('[data-part=agent-by] a') || {}).rel || ''}
"""
MENU = """
const menu = await until(() => { const x = document.querySelector('.modal.aw-doc [data-part=agent-roster-menu]');
  return x && x.dataset.ready === 'true' && x.querySelector('[data-part=composer-model-row]') && x; }, 20000);
// (Haskap's saved list shows first; the client's own, whose ids these are, a moment later.)
await until(() => menu.querySelector('[data-part=composer-model-row][data-id=haiku]'), 20000);
await new Promise(r => setTimeout(r, 250));
const r = menu.getBoundingClientRect(), b = document.querySelector('.modal.aw-doc [data-part=agent-roster-add]').getBoundingClientRect();
return {cls: menu.className, inSheet: !!menu.closest('.modal.aw-doc .sheet'),
  search: (menu.querySelector('[data-part=composer-model-search]') || {}).placeholder || '',
  focus: document.activeElement === menu.querySelector('[data-part=composer-model-search]'),
  plans: [...menu.querySelectorAll('[data-part=composer-model-plan]')].map(x => x.textContent),
  rows: [...menu.querySelectorAll('[data-part=composer-model-section] [data-part=composer-model-row]')].map(o => o.dataset.id),
  listed: [...menu.querySelectorAll('[data-part=composer-model-row][data-listed=true]')].map(o => o.dataset.id), label: menu.getAttribute('aria-label'),
  def: !!menu.querySelector('[data-part=composer-model-default]'),
  effort: !!menu.querySelector('[data-part=composer-effort]'),
  expanded: document.querySelector('.modal.aw-doc [data-part=agent-roster-add]').getAttribute('aria-expanded'),
  left: r.left, right: innerWidth - r.right, top: r.top, bottom: innerHeight - r.bottom, below: r.top - b.bottom,
  overflow: document.documentElement.scrollWidth - innerWidth}
"""


# Marks a test as a browser test (the page's own skips: no Chrome, no sandbox, no Landlock 6).
def _browser(f):
    for m in reversed(browser):
        f = m(f)
    return f


def _view(page, aid):
    return page.js(f"const ID = {aid!r};" + VIEW)


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _open_page(page, w, address="/#agent-profiles"):
    signin.open_signed_in(page, w, address)
    page.js("await until(() => document.getElementById('aw-tab-agents'), 30000); return 1")


# A link that changes Haskap's model: its View agent opens with the picker under its list (its
# search focused, its plan's section, Default, the one in use dimmed); choosing Zephyr puts it first
# and keeps the others after it, and the card says so. Escape closes the menu only. Shots at 1440
# and 390, light and dark.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
@_browser
def test_a_link_to_haskaps_model_opens_its_lists_picker(plan, tmp_path, width, height):  # noqa: F811
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"},
            [{"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _open_page(page, plan)
        page.js("awOpenAgent('haskap', {model: true}); return 1")
        # (Which Claude plan it is may be read a moment after the menu opens.)
        page.js("""await until(() => (document.querySelector('[data-part=agent-roster-menu] [data-part=composer-model-plan]')
            || {}).textContent === 'Claude Ultra', 10000).catch(() => 0); return 1""")
        got = page.js(MENU)
        assert "cmp-models" in got["cls"] and got["inSheet"] and got["expanded"] == "true", got
        assert got["search"] == "Search every model" and got["focus"], got
        assert got["plans"] == ["Claude Ultra"] and got["def"] and not got["effort"], got
        assert sorted(got["rows"]) == ["haiku", "opus", "sonnet", "zephyr"] and got["listed"] == ["haiku"], got
        assert got["left"] >= 7 and got["right"] >= 7 and got["top"] >= 7 and got["bottom"] >= 7, got
        assert got["overflow"] <= 1, got
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            _shot(page, f"haskap-menu-{width}-{scheme}.png")
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        page.click(".modal.aw-doc [data-part=agent-roster-menu] [data-part=composer-model-section] "
                   "[data-part=composer-model-row][data-id=zephyr]")
        after = page.js("""await until(() => !document.querySelector('[data-part=agent-roster-menu]')
              && /Zephyr/.test(document.querySelector('#agent-card-haskap .aw-model').innerText), 15000);
            return {rows: [...document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]')].map(r => r.innerText),
              open: !!document.querySelector('.modal.aw-doc'), focus: document.activeElement.dataset.part}""")
        assert after["open"] and after["focus"] == "agent-roster-add" and len(after["rows"]) == 3, after
        assert "Zephyr" in after["rows"][0], after
        cfg = ap.get("spec")
        assert cfg.primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
        assert [b["model"] for b in cfg.backups] == ["anthropic/claude-haiku-5-5", "anthropic/claude-sonnet-5-5"]
        # Pressed by itself, Add a model adds one last: every listed one is dimmed.
        page.click(".modal.aw-doc [data-part=agent-roster-add]")
        again = page.js(MENU)
        assert sorted(again["listed"]) == ["haiku", "sonnet", "zephyr"], again
        # Escape closes the menu, not the pop-up.
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=agent-roster-menu]'), 5000); return 1")
        assert page.js("return !!document.querySelector('.modal.aw-doc')")
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent of the person's and a guest: no Model row, the same list; a model added to the agent's
# goes last in its profile. Haskap's model is not touched.
@_browser
def test_the_list_is_the_one_place_for_every_agent(plan, tmp_path):  # noqa: F811
    from harness.catalog import custom
    from harness.haskap_agents import spread
    from tests.planning.test_custom_agents import EXPERIMENTER

    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    ap.save(mine.id, {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"},
            [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"}])
    haskap = ap.get("spec").primary
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _open_page(page, plan)
        critic = _view(page, "critic")
        assert not critic["model"] and critic["rows"] == [r["ref"] for r in spread.roster_view("critic")], critic
        page.js("document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1")
        v = _view(page, mine.id)
        assert not v["model"] and len(v["rows"]) == 2, v
        page.click(".modal.aw-doc [data-part=agent-roster-add]")
        got = page.js(MENU)
        assert sorted(got["listed"]) == ["haiku", "opus"] and not got["effort"], got
        page.click(".modal.aw-doc [data-part=agent-roster-menu] [data-part=composer-model-section] "
                   "[data-part=composer-model-row][data-id=sonnet]")
        page.js("await until(() => document.querySelectorAll('.modal.aw-doc [data-part=agent-roster-row]').length === 3"
                " && document.querySelector('.modal.aw-doc [data-part=agent-roster][data-state=saved]'), 15000); return 1")
        cfg = ap.get(mine.id)
        assert cfg.primary == {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"}
        assert [b["model"] for b in cfg.backups] == ["anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5"]
        assert ap.get("spec").primary == haskap, "Haskap's model is its own"
        assert not page.errors, page.errors
    finally:
        page.close()


# "Made by" links to the maker's GitHub page in a new tab: @haskap-oss for Haskap and the
# guests (on the pop-up and the cards), the person's own handle for an agent of theirs once
# GitHub is connected ("@you", unlinked, before).
@_browser
def test_made_by_links_to_github(world, tmp_path, monkeypatch):  # noqa: F811
    from harness.catalog import custom
    from tests.planning.test_custom_agents import EXPERIMENTER

    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open_page(page, world)
        cards = page.js("""return [...document.querySelectorAll('[data-part=agent-card]')].map(c => {
            const a = c.querySelector('.aw-by a'); return [c.id, a ? a.href : '', a ? a.target : '', a ? a.rel : '',
              c.querySelector('.aw-by').innerText]; })""")
        by = {c[0][len("agent-card-"):]: c[1:] for c in cards}
        assert by["haskap"][:2] == ["https://github.com/haskap-oss", "_blank"] and "noopener" in by["haskap"][2], by
        assert by["critic"][0] == "https://github.com/haskap-oss", by
        assert by[mine.id][0] == "" and by[mine.id][3] == "By @you", by
        for aid in ("haskap", "critic"):
            v = _view(page, aid)
            assert v["by"] == "https://github.com/haskap-oss" and v["target"] == "_blank" and "noopener" in v["rel"], v
            page.js("document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1")
        # GitHub connected as octo-cat: the person's agents are by @octo-cat, linked.
        page.js("awState.login = 'octo-cat'; render(); await until(() => document.querySelector("
                f"'#agent-card-{mine.id} .aw-by a'), 15000); return 1")
        v = _view(page, mine.id)
        assert v["by"] == "https://github.com/octo-cat" and v["target"] == "_blank" and "noopener" in v["rel"], v
        assert not page.errors, page.errors
    finally:
        page.close()


# An old address of an agent's editor opens Agents & workflows at its own address, with no
# editor (no backups, agent settings, label preview, Save, Cancel or Clear profile).
@_browser
def test_an_old_editor_address_opens_agents_and_workflows(world, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        for old in ("/#agent-profiles/spec", "/#agent-profiles/builder", "/#agent-profiles/ca-0123456789"):
            _open_page(page, world, old)
            got = page.js("""return {hash: location.hash, title: document.getElementById('title').textContent,
                editor: !!document.querySelector('.aprof, .chainpick, [id^=aprof-], [id^=pick-]'),
                text: document.getElementById('thread').innerText}""")
            assert got["hash"] == "#agent-profiles" and got["title"] == "Agents & workflows", (old, got)
            assert not got["editor"], (old, got)
            for gone in ("Add backup", "Live label preview", "Clear profile", "Profile default",
                         "Context management", "Five backups"):
                assert gone not in got["text"], (old, gone)
        assert not page.errors, page.errors
    finally:
        page.close()


# No page code links to an agent's editor (#agent-profiles/<id>): every link to an agent's
# model is Agents & workflows' own address, or its View agent.
def test_no_page_code_links_to_the_removed_editor():
    files = [UI / "index.html", *sorted((UI / "page").glob("*.js"))]
    hits = []
    for f in files:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            for m in re.finditer(r"#agent-profiles/", line):
                if "/^#agent-profiles" in line or line.lstrip().startswith("//"):
                    continue  # the redirect of the old addresses, and comments saying so
                hits.append(f"{f.name}:{n}: {line.strip()[:120]}")
                del m
    assert hits == [], hits
    for gone in ("chainPicker", "drawProfileEditor", "agentProfileSettingsControl", "agentSettingsForm",
                 "webSearchProfileControl", "contextProfileControl", "Add backup", "Clear profile",
                 "Live label preview"):
        assert not any(gone in f.read_text(encoding="utf-8") for f in files), gone
    assert not (UI / "page" / "context.js").exists()
