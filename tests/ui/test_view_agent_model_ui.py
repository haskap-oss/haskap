# tests/ui/test_view_agent_model_ui.py
# Purpose: View agent's model on the real page (page/myagents.js awModelMenu): the Model row's
#   Change opens the composer's own model picker (page/composer_models.js: Search models, a
#   section per plan by its name, the Default tag, Effort where the model takes one) anchored
#   in the pop-up; choosing saves at once and the row and card follow. Haskap's choice is the
#   composer's (Haskap's model for new conversations, its backups kept); an agent of the
#   person's saves its primary with PUT /api/agent-profiles/<id>, its backups kept, and keeps no
#   effort; a guest has no Change (its Model line is its default roster's first model). An old #agent-profiles/<id> address opens Agents and
#   workflows, and no page code links to the editor that was there. "Made by" links to the
#   maker's GitHub page. Screenshots of the open menu at 1440 and 390, light and dark
#   (HASKAP_TEST_SHOTS).
# Used by: pytest browser runs; no model or provider is contacted (the Claude plan's client is
#   tests/ui/test_model_picker.py's stand-in).

from __future__ import annotations

import re
from pathlib import Path

import pytest

from harness.runtime import agent_profiles as ap
from harness.runtime import confine
from harness.ui import agents_page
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
return {model: m.querySelector('[data-part=agent-model-line]').innerText,
  change: !!m.querySelector('#agent-change-model'),
  by: (m.querySelector('[data-part=agent-by] a') || {}).href || '',
  target: (m.querySelector('[data-part=agent-by] a') || {}).target || '',
  rel: (m.querySelector('[data-part=agent-by] a') || {}).rel || ''}
"""
MENU = """
const menu = await until(() => { const x = document.querySelector('.modal.aw-doc [data-part=agent-model-menu]');
  return x && x.dataset.ready === 'true' && x.querySelector('[data-part=composer-model-row]') && x; }, 20000);
await new Promise(r => setTimeout(r, 250));
const r = menu.getBoundingClientRect(), b = document.getElementById('agent-change-model').getBoundingClientRect();
return {cls: menu.className, inSheet: !!menu.closest('.modal.aw-doc .sheet'),
  search: (menu.querySelector('[data-part=composer-model-search]') || {}).placeholder || '',
  focus: document.activeElement === menu.querySelector('[data-part=composer-model-search]'),
  plans: [...menu.querySelectorAll('[data-part=composer-model-plan]')].map(x => x.textContent),
  rows: [...menu.querySelectorAll('[data-part=composer-model-section] [data-part=composer-model-row]')].map(o => o.dataset.id),
  on: [...menu.querySelectorAll('[data-part=composer-model-row][aria-selected=true]')].map(o => o.dataset.id),
  def: !!menu.querySelector('[data-part=composer-model-default]'),
  effort: !!menu.querySelector('[data-part=composer-effort]'),
  expanded: document.getElementById('agent-change-model').getAttribute('aria-expanded'),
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


# Haskap: Change opens the composer's picker in the pop-up (its search focused, its plan's
# section, Default, the model in use ticked); choosing Zephyr saves Haskap's model for new
# conversations with its backup kept, the row and the card say it, and Effort (Zephyr takes one)
# shows when the menu opens again. Escape closes the menu only. Shots at 1440 and 390, light
# and dark.
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
@_browser
def test_haskap_s_change_is_the_composer_s_picker(plan, tmp_path, width, height):  # noqa: F811
    ap.save("spec", {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"},
            [{"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}])
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _open_page(page, plan)
        v = _view(page, "haskap")
        assert v["change"] and "Haiku" in v["model"], v
        page.click("#agent-change-model")
        got = page.js(MENU)
        assert "cmp-models" in got["cls"] and got["inSheet"] and got["expanded"] == "true", got
        assert got["search"] == "Search every model" and got["focus"], got
        assert got["plans"] == ["Claude Ultra"] and got["def"], got
        # (The model in use first, then the client's own order.)
        assert got["rows"] == ["haiku", "opus", "zephyr", "sonnet"] and got["on"] == ["haiku"], got
        assert got["left"] >= 7 and got["right"] >= 7 and got["top"] >= 7 and got["bottom"] >= 7, got
        assert got["overflow"] <= 1, got
        for scheme in ("light", "dark"):
            page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            _shot(page, f"haskap-menu-{width}-{scheme}.png")
        page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])
        page.click(".modal.aw-doc [data-part=agent-model-menu] [data-part=composer-model-section] "
                   "[data-part=composer-model-row][data-id=zephyr]")
        after = page.js("""await until(() => !document.querySelector('[data-part=agent-model-menu]')
              && /Zephyr/.test(document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText), 15000);
            return {line: document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText,
              card: document.querySelector('#agent-card-haskap .aw-model').innerText,
              open: !!document.querySelector('.modal.aw-doc'), focus: document.activeElement.id}""")
        assert after["open"] and after["focus"] == "agent-change-model", after
        assert "Zephyr" in after["line"] and "Zephyr" in after["card"], after
        cfg = ap.get("spec")
        assert cfg.primary == {"route": "claude-code", "model": "anthropic/claude-zephyr-9"}
        assert [b["model"] for b in cfg.backups] == ["anthropic/claude-sonnet-5-5"], "its backup is kept"
        page.click("#agent-change-model")
        again = page.js(MENU)
        assert again["on"] == ["zephyr"] and again["effort"], again
        # Escape closes the menu, not the pop-up.
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=agent-model-menu]'), 5000); return 1")
        assert page.js("return !!document.querySelector('.modal.aw-doc')")
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent of the person's: Change opens the same picker for it (no Effort: it keeps none);
# choosing saves its primary through PUT /api/agent-profiles/<id> with its backup as saved;
# Haskap's model is not touched. A guest has no Change, only its words.
@_browser
def test_a_custom_agent_s_change_saves_its_primary_and_a_guest_has_none(plan, tmp_path):  # noqa: F811
    from harness.catalog import custom
    from tests.planning.test_custom_agents import EXPERIMENTER

    mine = custom.create({**EXPERIMENTER, "name": "Experiment runner"})
    ap.save(mine.id, {"route": "claude-code", "model": "anthropic/claude-haiku-5-5"},
            [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"}])
    haskap = ap.get("spec").primary
    page = Page(tmp_path / "chrome", width=1440, height=900)
    try:
        _open_page(page, plan)
        critic = _view(page, "critic")
        # Its Model line is its default roster's first model (from the Claude plan connected).
        from harness.haskap_agents import spread

        rows = spread.roster_view("critic")
        assert rows and critic["model"] == agents_page._guest_model(rows, True), (critic, rows)
        assert not critic["change"] and critic["model"].startswith(rows[0]["name"] + " · "), critic
        page.js("document.querySelector('.modal.aw-doc [data-part=pop-close]').click(); return 1")
        v = _view(page, mine.id)
        assert v["change"], v
        page.click("#agent-change-model")
        got = page.js(MENU)
        assert got["on"] == ["haiku"] and not got["effort"], got
        page.click(".modal.aw-doc [data-part=agent-model-menu] [data-part=composer-model-section] "
                   "[data-part=composer-model-row][data-id=sonnet]")
        line = page.js("""await until(() => /Sonnet/.test(document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText), 15000);
            return document.querySelector('.modal.aw-doc [data-part=agent-model-line]').innerText""")
        assert "Sonnet" in line and "then 1 backup" in line, line
        cfg = ap.get(mine.id)
        assert cfg.primary == {"route": "claude-code", "model": "anthropic/claude-sonnet-5-5"}
        assert [b["model"] for b in cfg.backups] == ["anthropic/claude-opus-5-5"]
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


# An old address of an agent's editor opens Agents and workflows at its own address, with no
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
            assert got["hash"] == "#agent-profiles" and got["title"] == "Agents and workflows", (old, got)
            assert not got["editor"], (old, got)
            for gone in ("Add backup", "Live label preview", "Clear profile", "Profile default",
                         "Context management", "Five backups"):
                assert gone not in got["text"], (old, gone)
        assert not page.errors, page.errors
    finally:
        page.close()


# No page code links to an agent's editor (#agent-profiles/<id>): every link to an agent's
# model is Agents and workflows' own address, or its View agent.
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
