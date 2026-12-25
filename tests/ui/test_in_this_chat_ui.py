# tests/ui/test_in_this_chat_ui.py
# Purpose: In this chat on the real page (page/new_planner.js npHere, npHereList, npHereJoin,
#   npSuggest; harness.haskap_agents.places and spread): the button is at the top of every
#   conversation, quiet while Haskap is alone there; its panel lists Haskap and each agent with its
#   model, then Open to join with "2 of 4 places", − and +, and Spread models, which redraws the
#   models in the list at once; both save as they change and keep the keyboard's focus. In Ask mode
#   an agent whose area comes up is offered on a card, "Critic would like to join", with Let it in
#   and Not now; in Checks pass it joins with its quiet line; closed, no one does; Haskap's own
#   change of the places in Full auto is one quiet line. The approval pop-up says what each mode
#   does in chats. At 1280 and 390 wide, light and dark, in Arabic
#   mirrored. Screenshots (HASKAP_TEST_SHOTS, in-this-chat).
# Used by: pytest browser runs; no model or provider is contacted (the world of
#   tests/ui/test_group_chat_ui.py; with no search model there, areas are matched by their words).

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, hosting, places, spread
from harness.runtime import approval_settings
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import (  # noqa: F401
    CHATGPT,
    CLAUDE,
    SIZES,
    _conv,
    _open,
    chat,
)
from tests.ui.test_model_picker import _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("in-this-chat")
ROW = [{"route": "claude-code", "model": "anthropic/claude-opus-5-5"},
       {"route": "chatgpt", "model": "openai/gpt-6-astra"}]
AREA = "Which failure modes are missing here?"

# The button, its panel (opened if it is not) and what each holds; %s must hold first.
PANEL = """
const b = await until(() => document.querySelector('.hdr [data-part=np-here]'), 20000);
if (b.getAttribute('aria-expanded') !== 'true') b.click();
await until(() => document.querySelector('.popover [data-part=np-here-set]') && (%s), 20000);
await new Promise(r => setTimeout(r, 350));
const p = document.querySelector('.popover'), j = p.querySelector('[data-part=np-here-join]'), m = p.querySelector('[data-part=np-here-models]');
const sw = x => x && x.querySelector('[role=switch]'), box = p.getBoundingClientRect();
const inside = [...p.querySelectorAll('button, b, .dim')].every(x => { const r = x.getBoundingClientRect(); return r.left >= box.left - 1 && r.right <= box.right + 1; });
return {label: b.getAttribute('aria-label'), alone: b.hasAttribute('data-alone'),
  agents: [...p.querySelectorAll('[data-part=np-here-agent]')].map(x => [x.dataset.agent, (x.querySelector('.dim') || {}).innerText || '']),
  join: j && j.querySelector('.dim').innerText, open: j && sw(j).getAttribute('aria-checked'), openName: j && sw(j).getAttribute('aria-label'),
  about: j && document.getElementById(sw(j).getAttribute('aria-describedby')).innerText,
  steps: j ? [...j.querySelectorAll('[data-part=np-here-fewer], [data-part=np-here-more]')].map(x => [x.getAttribute('aria-label'), x.disabled]) : [],
  spread: sw(m).getAttribute('aria-checked'), knot: !!m.querySelector('.np-here-knot path'), said: (p.querySelector('[data-part=np-here-said]') || {}).innerText,
  focus: (document.activeElement.dataset || {}).part || '', inside, side: document.documentElement.scrollWidth > innerWidth + 1}
"""
CARD = """if (typeof npRefresh === 'function') npRefresh();
await until(() => %s, 20000);
const c = [...document.querySelectorAll('[data-part=np-join]')].pop(); if (c) c.scrollIntoView({block: 'center'});
await new Promise(r => setTimeout(r, 200));
return {words: c && c.innerText.replace(/\\s+/g, ' ').trim(), role: c && c.getAttribute('role'), name: c && c.getAttribute('aria-label'),
  buttons: c ? [...c.querySelectorAll('button')].map(b => b.innerText) : [], cards: document.querySelectorAll('[data-part=np-join]').length,
  quiet: [...document.querySelectorAll('.np-quiet')].map(x => x.innerText.trim()), side: document.documentElement.scrollWidth > innerWidth + 1}
"""


# The page as it is in light and dark, ``show`` scrolled into view first.
def _shots(page, name, show=""):
    for scheme in ("light", "dark"):
        _media(page, scheme)
        if show:
            page.js("await new Promise(r => setTimeout(r, 400)); [...document.querySelectorAll('" + show
                    + "')].pop().scrollIntoView({block: 'center'}); return 1")
        if SHOTS.name:
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 250)); return 1")
            page.shot(SHOTS / f"{name}-{scheme}.png")
    _media(page, "light")


# Says ``text`` as the person, and waits until the turn and what follows it have ended.
def _say(page, chat, cid, text, *turns):  # noqa: F811
    for t in turns:
        chat["ctl"].queue.append(t)
    page.js("const r = await post('/api/agents/c/" + cid + "/say', {text: " + repr(text) + "});"
            " if (!r.accepted) throw new Error(JSON.stringify(r));"
            " await until(async () => !(await api('/api/agents/c/" + cid + "')).speaking, 30000); return 1")


# With no other agent, the button is there, quiet; the panel's switches and − and + change the
# chat, one after another with the keyboard's focus kept, and stop at 1.
@pytest.mark.parametrize("width,height", SIZES)
def test_the_panel_with_no_agent_and_with_two(chat, tmp_path, monkeypatch, width, height):  # noqa: F811
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [CLAUDE, CHATGPT])
    for gid in ("critic", "reviewer"):
        spread.save_roster(gid, ROW)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        cid = _open(page, chat)
        got = page.js(PANEL % "true")
        assert got["label"] == "In this chat: Haskap" and got["alone"], got
        assert [a[0] for a in got["agents"]] == ["haskap"] and got["join"] == "0 of 4 places", got
        assert got["open"] == "true" and got["openName"] == "Open to join" and got["about"] == got["join"], got
        assert got["steps"] == [["One place fewer", False], ["One place more", False]], got
        assert got["spread"] == "false" and got["knot"] and got["inside"] and not got["side"], got
        _shots(page, f"panel-no-agent-{width}")
        page.press("Escape")
        page.js("await until(() => !document.querySelector('.popover'), 5000); return 1")
        if width > 640:
            _shots(page, f"button-no-agent-{width}")

        for gid in ("critic", "reviewer"):
            groupchat.invite(cid, gid, available=[CLAUDE, CHATGPT])
        page.js("npRefresh(); return 1")
        got = page.js(PANEL % "document.querySelectorAll('[data-part=np-here-agent]').length === 3")
        claude = spread.name_of(CLAUDE)
        assert got["agents"] == [["haskap", claude], ["critic", claude], ["reviewer", claude]], got
        assert got["label"] == "In this chat: 2 agents" and not got["alone"], got
        assert got["join"] == "2 of 4 places" and got["inside"] and not got["side"], got
        _shots(page, f"panel-two-agents-spread-off-{width}")

        # Spread models on: the list shows the models they are on now; off, their first again.
        page.click("[data-part=np-here-spread]")
        critic = "document.querySelector('[data-agent=critic][data-part=np-here-agent] .dim').innerText"
        got = page.js(PANEL % f"{critic} !== '{claude}'")
        assert got["spread"] == "true" and got["agents"][1] == ["critic", spread.name_of(CHATGPT)], got
        assert got["focus"] == "np-here-spread" and _conv(cid).doc["chat_spread"] is True, got
        _shots(page, f"panel-two-agents-spread-on-{width}")
        page.click("[data-part=np-here-spread]")
        got = page.js(PANEL % f"{critic} === '{claude}'")
        assert got["spread"] == "false" and got["agents"][1] == ["critic", claude], got

        # Fewer places than are taken: "2 of 1", and no fewer than 1; what was pressed keeps the focus.
        for n in (3, 2, 1):
            page.click("[data-part=np-here-fewer]")
            got = page.js(PANEL % f"/2 of {n} places/.test(document.querySelector('[data-part=np-here-join]').innerText)")
        assert got["steps"][0] == ["One place fewer", True] and got["focus"].startswith("np-here-"), got
        page.click("[data-part=np-here-more]")
        got = page.js(PANEL % "/2 of 2 places/.test(document.querySelector('[data-part=np-here-join]').innerText)")
        assert got["focus"] == "np-here-more" and places.of(_conv(cid).doc) == 2, got
        # Closed: only the person brings agents in; no number to change.
        page.click("[data-part=np-here-open]")
        got = page.js(PANEL % "document.querySelector('[data-part=np-here-open]').getAttribute('aria-checked') === 'false' && !document.querySelector('[data-part=np-here-more]')")
        assert got["join"] == "Only you bring agents in" and got["focus"] == "np-here-open", got
        assert not places.is_open(_conv(cid).doc) and not got["said"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# Ask: the Critic, not in the chat, is offered on a card; Not now folds it; the plan changed, it is
# offered again, and Let it in brings it in to answer. Then closed: nobody is offered.
@pytest.mark.parametrize("width,height", SIZES)
def test_the_card_of_an_agent_that_would_like_to_join(chat, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        cid = _open(page, chat)
        _say(page, chat, cid, AREA, [("text", "The export has one retry and no limit on the file’s size.")])
        got = page.js(CARD % "document.querySelector('[data-part=np-join-yes]')")
        assert got["words"] == "Critic would like to join Let it in Not now" and got["cards"] == 1, got
        assert got["role"] == "group" and got["name"] == "Critic would like to join" and not got["side"], got
        assert _conv(cid).doc["guests"] == []
        _shots(page, f"join-card-{width}", "[data-part=np-join]")
        page.click("[data-part=np-join-no]")
        got = page.js(CARD % "!document.querySelector('[data-part=np-join-no]')")
        assert got["words"] == "Critic would like to join You said not now.", got

        conv = _conv(cid)
        conv.doc["task"] = {**conv.doc["task"], "version": 7}
        conv.save()
        _say(page, chat, cid, AREA, [("text", "Two more now.")])
        page.js(CARD % "document.querySelectorAll('[data-part=np-join]').length === 2 && document.querySelector('[data-part=np-join-yes]')")
        chat["ctl"].queue.append([("call", "give_verdict", {"verdict": "agree", "summary": "One gap."}),
                                  ("text", "A dropped connection is not retried.")])
        page.click("[data-part=np-join-yes]")
        got = page.js(CARD % "[...document.querySelectorAll('.np-msg[data-who=guest]')].some(x => /dropped connection/.test(x.innerText))")
        assert got["words"] == "Critic would like to join You said yes." and got["buttons"] == [], got
        assert [g["id"] for g in _conv(cid).doc["guests"]] == ["critic"]
        assert not page.errors, page.errors
    finally:
        page.close()


# Checks pass: it joins by itself with its usual quiet line; Haskap's own change in Full auto is
# one quiet line; a closed chat brings no one.
def test_it_joins_by_itself_in_the_other_modes(chat, tmp_path):  # noqa: F811
    approval_settings.save("auto_checks")
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.set_chat(cid, is_open=False)
        _say(page, chat, cid, AREA, [("text", "One retry.")])
        assert _conv(cid).doc["guests"] == []
        groupchat.set_chat(cid, is_open=True)
        _say(page, chat, cid, AREA, [("text", "One retry.")],
             [("call", "give_verdict", {"verdict": "agree", "summary": "One gap."}), ("text", "A dropped connection.")])
        got = page.js(CARD % "document.querySelectorAll('.np-quiet').length")
        assert got["cards"] == 0 and any(q.startswith("Critic joined") for q in got["quiet"]), got
        approval_settings.save("full_auto")
        conv = _conv(cid)
        conv.doc.pop("places_by_person", None)
        [tool] = places.specs(conv)
        assert not tool.handler({"places": 6, "open": False})[1]
        conv.save()
        got = page.js(CARD % "document.querySelectorAll('[data-part=np-join-change]').length === 2")
        assert got["quiet"][-2:] == ["Haskap set this chat’s places for agents to 6",
                                     "Haskap closed this chat to other agents"], got
        assert not page.errors, page.errors
    finally:
        page.close()


# The approval pop-up over a conversation: each mode's line about the chats, once what the mode covers,
# and at phone width the Help button is out of its way, back once it closes.
@pytest.mark.parametrize("width,height", SIZES)
def test_the_approval_menu_says_what_each_mode_does_in_chats(chat, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        _open(page, chat)
        fab = "getComputedStyle(document.querySelector('.help-fab')).visibility"
        page.js("await until(() => document.querySelector('#box [data-part=composer-approval]:not([hidden])')"
                " && document.querySelector('.help-fab'), 30000); return 1")
        page.click("#box [data-part=composer-approval]")
        got = page.js("""const m = await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready][data-ui-menu=open]'), 15000);
          return {chats: [...m.querySelectorAll('[data-part=composer-approval-chats]')].map(x => x.innerText),
            scope: [...m.querySelectorAll('[data-part=composer-approval-scope]')].map(x => x.innerText), fab: """ + fab + "}")
        assert got["chats"] == list(approval_settings.CHATS.values()), got
        assert got["scope"] == [approval_settings.SCOPE], got
        assert got["fab"] == ("hidden" if width <= 760 else "visible"), got
        _shots(page, f"approval-menu-{width}")
        page.press("Escape")
        page.js("await until(() => !document.querySelector('[data-part=composer-approval-menu]') && " + fab + " === 'visible', 5000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()


# Arabic: the panel is mirrored (the switch at the left), everything inside it.
def test_the_panel_in_arabic(chat, tmp_path, monkeypatch):  # noqa: F811
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    page = Page(tmp_path / "chrome-ar", width=390, height=844)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=[CLAUDE])
        page.js("npRefresh(); return 1")
        got = page.js(PANEL % "document.querySelectorAll('[data-part=np-here-agent]').length === 2")
        assert got["inside"] and not got["side"] and got["join"] and "4" in got["join"], got
        assert page.js("""const j = document.querySelector('[data-part=np-here-join]');
          return j.querySelector('[role=switch]').getBoundingClientRect().right < j.querySelector('b').getBoundingClientRect().left""")
        _shots(page, "panel-ar-390")
        assert not page.errors, page.errors
    finally:
        page.close()
