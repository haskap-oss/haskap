# tests/ui/test_group_chat_ui.py
# Purpose: The group chat on the real page (harness.haskap_agents.floor and groupchat;
#   page/new_planner.js, index.html's composer): three agents in one conversation stay, each with
#   a chip in the "In this chat" strip at the top (Haskap first, then each agent with its model
#   and ×) and the "who's on what" line from their claimed topics; a message sent while an agent
#   is still answering stops it (Send works while it speaks) and a quiet line says "Critic stopped
#   to let you speak"; × on a chip makes the agent leave with the quiet line "Reviewer left · you
#   removed it"; an agent not used in a while is asked about only in the corner notification,
#   with Remove and Keep, never in the chat. At 1280 and 390 wide, light and dark, with no
#   sideways scroll. Screenshots of the strip, the quiet lines and the notification
#   (HASKAP_TEST_SHOTS, group-chat).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (Haskap's
#   and the agents' sessions are the planner stand-in: tests/support/planner_standin.py; the
#   connections are tests/ui/test_model_picker.py's six).

from __future__ import annotations

import time

import pytest

from harness.haskap_agents import floor, groupchat, planner
from tests.haskap_agents.test_haskap_agents import TASK
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support import planner_standin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_model_picker import (  # noqa: F401
    _media,
    _start,
    pytestmark,
    six,
)

SHOTS = shots_folder("group-chat")
CLAUDE = "claude-code/claude-opus-5-5"
CHATGPT = "chatgpt/gpt-6-astra"
BOTH = [CLAUDE, CHATGPT]
SIZES = [(1280, 900), (390, 844)]

STRIP = """
await until(() => document.querySelector('[data-part=np-here]')
  && document.querySelectorAll('[data-part=np-here] [data-part=np-chip]').length === %d, 20000);
const s = document.querySelector('[data-part=np-here]');
const chips = [...s.querySelectorAll('[data-part=np-chip]')];
const r = s.getBoundingClientRect();
return {agents: chips.map(c => c.dataset.agent), words: chips.map(c => c.innerText.replace(/\\s+/g, ' ').trim()),
  x: chips.map(c => (c.querySelector('[data-part=np-chip-remove]') || {}).getAttribute ? c.querySelector('[data-part=np-chip-remove]').getAttribute('aria-label') : ''),
  onWhat: (s.querySelector('[data-part=np-on-what]') || {}).innerText || '',
  label: s.getAttribute('aria-label'), top: r.top, width: r.width,
  firstInPage: document.querySelector('[data-part=agent-conversation] .np-page').firstElementChild === s,
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""

NOTICES = """if (typeof npRefresh === 'function') npRefresh();
await until(() => [...document.querySelectorAll('[data-part=np-notice]')].some(n => n.innerText.trim() === %r), 20000);
const n = [...document.querySelectorAll('[data-part=np-notice]')];
n[n.length - 1].scrollIntoView({block: 'center'});
return n.map(x => [x.innerText.trim(), x.className, x.getAttribute('role')])"""


@pytest.fixture
def chat(six, monkeypatch):  # noqa: F811
    ctl = planner_standin.install(monkeypatch)
    # A guest's catalog skill, without its catalog source fetched here; the plan's entries count
    # as installed (nothing is installed in a test).
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    floor.reset()
    yield {"world": six, "ctl": ctl}
    ctl.holding.clear()
    floor.reset()


def _shot(page, name):
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / name)


def _shots(page, name, width):
    for scheme in ("light", "dark"):
        _media(page, scheme)
        _shot(page, f"{name}-{width}-{scheme}.png")
    _media(page, "light")


def _conv(cid):
    from harness.haskap_agents.conversation import load
    from harness.haskap_agents.planner import Planner

    return load(Planner, cid)


# A conversation with a proposed plan, opened on the page. Returns its id.
def _open(page, chat, request="Stream the export"):
    chat["ctl"].queue.append([("call", "propose_task", TASK), ("text", "Proposed.")])
    _start(page, chat["world"])
    return page.js("const r = await post('/api/agents/planner', {request: " + repr(request)
                   + ", connection: '" + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                   " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000);"
                   " await until(() => document.querySelector('[data-part=agent-conversation]'), 15000); return r.id")


def _three(cid):
    for gid, topic in (("critic", "failure modes"), ("reviewer", "the API"),
                       ("red-team", "security risks")):
        groupchat.invite(cid, gid, available=BOTH)
        told, refused = floor.claim(_conv(cid), gid, groupchat.find(gid).name, topic)
        assert not refused, told


# Three agents in one conversation: the strip at the top with Haskap's chip, then each agent's with
# its model and ×, and who's on what; a message sent while the Critic is still answering stops it
# ("Critic stopped to let you speak"), and the Critic answers the new message instead; × on the
# Reviewer's chip makes it leave with a quiet line.
@pytest.mark.parametrize("width,height", SIZES)
def test_three_agents_the_strip_who_is_on_what_and_the_quiet_lines(chat, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        _three(cid)
        page.js("if (typeof npRefresh === 'function') npRefresh(); return 1")
        got = page.js(STRIP % 4)
        assert got["agents"] == ["haskap", "critic", "reviewer", "red-team"], got
        assert got["words"][0].startswith("Haskap"), got
        assert got["words"][1].startswith("C Critic ·") and got["words"][1].endswith("×"), got
        assert got["x"][1:] == ["Remove Critic from this chat", "Remove Reviewer from this chat",
                                "Remove Red team from this chat"], got
        assert got["onWhat"] == ("Who's on what: Critic → failure modes · Reviewer → the API · "
                                 "Red team → security risks"), got
        assert got["label"] == "In this chat" and got["firstInPage"] and not got["side"], got
        assert page.js("return document.getElementById('input').placeholder") == \
            "Message Haskap and the agents here, or type @ to bring one in"
        _shots(page, "strip", width)

        # The Critic starts answering and is still writing when the person sends again.
        ctl.started.clear()
        ctl.holding.set()
        page.js("const r = await post('/api/agents/c/" + cid + "/say', {text: '@critic what could fail?'});"
                " if (!r.accepted) throw new Error(JSON.stringify(r)); if (typeof npRefresh === 'function') npRefresh(); return 1")
        assert ctl.started.wait(20)
        page.js("await until(() => { const v = agentViews.get('" + cid + "') || {};"
                " return v.floor && v.floor.speaker === 'critic'; }, 20000); return 1")
        # Typing while it speaks: the control sends (the person goes first).
        page.js("const i = document.getElementById('input'); i.focus(); i.value = 'Actually, only internal callers matter.';"
                " i.dispatchEvent(new Event('input', {bubbles: true}));"
                " await until(() => document.getElementById('send').dataset.mode === 'send' && !document.getElementById('send').disabled, 10000); return 1")
        ctl.queue.append([("text", "Understood: internal callers only.")])
        ctl.queue.append([("call", "give_verdict", {"verdict": "agree", "summary": "Two places."}),
                          ("text", "Then it is reports/pdf.py and the CLI.")])
        page.click("#send")
        page.js("await until(() => !document.getElementById('input').value, 15000); return 1")
        notices = page.js(NOTICES % "Critic stopped to let you speak")
        assert ["Critic stopped to let you speak", "np-notice", "status"] in notices, notices
        # (Only now that the Critic's stopped reply has ended do the next turns go on.)
        ctl.holding.clear()
        page.js("await until(async () => { const v = await api('/api/agents/c/" + cid + "');"
                " return !v.speaking && v.messages.some(m => m.who === 'guest'); }, 30000);"
                " if (typeof npRefresh === 'function') npRefresh();"
                " await until(() => [...document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=guest]')]"
                ".some(m => /reports\\/pdf\\.py/.test(m.innerText)), 20000); return 1")
        said = page.js("return [...document.querySelectorAll('[data-part=np-messages] > *')].map(x => x.innerText.replace(/\\s+/g, ' ').trim())")
        i = next(k for k, t in enumerate(said) if t == "Critic stopped to let you speak")
        assert said[i + 1].endswith("Actually, only internal callers matter."), said
        assert any("Critic" in t and "reports/pdf.py and the CLI" in t for t in said[i + 1:]), said
        _shots(page, "stopped-line", width)

        # × on the Reviewer's chip: it leaves, said quietly; the others stay.
        page.click("[data-part=np-here] [data-part=np-chip][data-agent=reviewer] [data-part=np-chip-remove]")
        notices = page.js(NOTICES % "Reviewer left · you removed it")
        assert ["Reviewer left · you removed it", "np-notice", "status"] in notices, notices
        got = page.js(STRIP % 3)
        assert got["agents"] == ["haskap", "critic", "red-team"], got
        assert "Reviewer" not in got["onWhat"] and not got["side"], got
        _shots(page, "left-line", width)
        assert not page.errors, page.errors
    finally:
        ctl.holding.clear()
        page.close()


HAND = """
await until(() => document.querySelector('.vcall .vc-tile[data-member=critic]'), 20000);
await until(() => document.querySelector('.vcall .vc-tile[data-member=critic][data-state=hand]'), 20000);
const t = document.querySelector('.vcall .vc-tile[data-member=critic]');
const tiles = [...document.querySelectorAll('.vcall .vc-tile')];
const box = r => { const b = r.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; };
return {state: t.querySelector('.vc-state').innerText.trim(), label: t.getAttribute('aria-label'),
  icon: !!t.querySelector('.vc-state .vc-hand-ico'), others: tiles.filter(x => x !== t).map(x => x.dataset.state || ''),
  sizes: tiles.map(box), side: document.documentElement.scrollWidth > innerWidth + 1}
"""


# On a call the agent raises a hand instead of speaking: only its tile says so ("Hand raised",
# with a small hand); every tile keeps its size and place.
@pytest.mark.parametrize("width,height", SIZES)
def test_a_raised_hand_shows_on_the_agents_tile_on_a_call(chat, tmp_path, monkeypatch,
                                                          width, height):
    from harness.voice import call, call_route, speech, stage
    from tests.voice.test_voice_call_ui import Engine, _tone

    monkeypatch.setattr(call_route, "ready", lambda: None)
    monkeypatch.setattr(speech, "sample", lambda v: (16000, _tone(0.5)))
    monkeypatch.setattr(stage, "start_install", stage.state)
    monkeypatch.setattr(call, "make_engine", Engine)
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        page.js("window.HaskapCall.start('" + cid + "'); await until(() => document.querySelectorAll('.vcall .vc-tile').length === 3, 30000); return 1")
        before = page.js("await new Promise(r => setTimeout(r, 400));"
                         " return {sizes: [...document.querySelectorAll('.vcall .vc-tile')].map(x => {"
                         " const b = x.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; })}")
        c = call.get(cid)
        assert c is not None
        c.raise_hand("critic")
        got = page.js(HAND)
        assert got["state"] == "Hand raised" and got["icon"], got
        assert got["label"] == "Critic, hand raised" and got["others"] == ["", ""], got
        assert got["sizes"] == before["sizes"] and not got["side"], (got, before)
        _shots(page, "call-hand", width)
        c._lower_hand("critic")
        page.js("await until(() => !document.querySelector('.vcall .vc-tile[data-state=hand]'), 20000); return 1")
        assert not page.errors, page.errors
    finally:
        for x in list(call.CALLS.values()):
            x.ended = True
        call.CALLS.clear()
        page.close()


TOAST = """if (typeof npRefresh === 'function') npRefresh();
await until(() => document.querySelector('[data-part=np-idle-line][data-agent=%s]'), 20000);
const t = document.querySelector('[data-part=np-idle-line][data-agent=%s]');
const r = t.getBoundingClientRect();
return {text: t.querySelector('.np-idle-text').innerText,
  buttons: [...t.querySelectorAll('.np-idle-actions button')].map(b => b.innerText),
  inside: r.left >= 0 && r.right <= innerWidth + 1, role: t.getAttribute('role'),
  side: document.documentElement.scrollWidth > innerWidth + 1,
  inChat: !!t.closest('[data-part=agent-conversation]'), card: !!t.closest('#toasts')}
"""


def _idle(cid, gid):
    conv = _conv(cid)
    old = time.time() - floor.IDLE_SECONDS - 60
    with conv.mu:
        for g in conv.doc["guests"]:
            if g["id"] == gid:
                g.update(invited_at=old, active_at=old)
    conv.save()


# An agent not used in 20 minutes: a quiet line in the conversation asks, in plain words, with
# Remove and Keep (not a card, not a message); Keep keeps it and the line does not come back; Remove
# makes it leave with the quiet line, as × does. Nothing about it goes into the chat's messages.
@pytest.mark.parametrize("width,height", SIZES)
def test_an_idle_agent_is_asked_about_in_a_quiet_line_with_remove_and_keep(chat, tmp_path,
                                                                          width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        groupchat.invite(cid, "reviewer", available=BOTH)
        before = len(planner.get(cid)["messages"])
        _idle(cid, "critic")
        got = page.js(TOAST % ("critic", "critic"))
        assert got["text"] == ("You haven’t used Critic in a while. Keeping it up to date uses "
                               "your plan’s usage. Remove it?"), got
        assert got["buttons"] == ["Remove", "Keep"] and got["role"] == "status", got
        assert got["inside"] and not got["side"] and got["inChat"] and not got["card"], got
        _shots(page, "idle-line", width)
        page.click("[data-part=np-idle-line][data-agent=critic] [data-part=np-idle-keep]")
        page.js("await until(() => !document.querySelector('[data-part=np-idle-line]'), 10000); return 1")
        page.js("await until(async () => !(await api('/api/agents/c/" + cid + "')).here.idle.length, 10000); return 1")
        # Kept: still here, nothing said in the chat, and not asked again on a fresh page.
        v = planner.get(cid)
        assert [g["id"] for g in v["guests"]] == ["critic", "reviewer"]
        assert len(v["messages"]) == before
        page.js("location.reload(); return 1")
        page.js("await until(() => document.querySelector('[data-part=np-here]'), 30000);"
                " await new Promise(r => setTimeout(r, 800)); return 1")
        assert not page.js("return !!document.querySelector('[data-part=np-idle-line]')")
        # Remove: it leaves with the quiet line.
        _idle(cid, "reviewer")
        page.js(TOAST % ("reviewer", "reviewer"))
        page.click("[data-part=np-idle-line][data-agent=reviewer] [data-part=np-idle-remove]")
        notices = page.js(NOTICES % "Reviewer left · you removed it")
        assert ["Reviewer left · you removed it", "np-notice", "status"] in notices, notices
        v = planner.get(cid)
        assert [g["id"] for g in v["guests"]] == ["critic"]
        assert [m["text"] for m in v["messages"][before:]] == ["Reviewer left · you removed it"]
        assert not page.errors, page.errors
    finally:
        page.close()
