# tests/ui/test_group_chat_ui.py
# Purpose: The group chat on the real page (harness.haskap_agents.floor and groupchat;
#   page/new_planner.js, index.html's composer): three agents in one conversation stay, each with
#   its mark on the "In this chat" button at the start of the top bar, across from Workspace, whose
#   list has Haskap first, then each agent with its model and Remove, with no topic line (an agent's area is what it is, never claimed); a message sent while an agent
#   is still answering stops it (Send works while it speaks) and a quiet line says "Critic stopped
#   to let you speak"; Remove makes the agent leave with the quiet line "Reviewer left · you
#   removed it"; outside Full auto Haskap's invitation is a suggestion with Invite, and the guest
#   comes only when chosen. At 1280 and 390 wide, light and dark, with no sideways scroll. Screenshots of
#   the button, its list and the quiet lines (HASKAP_TEST_SHOTS, group-chat).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (Haskap's
#   and the agents' sessions are the planner stand-in: tests/support/planner_standin.py; the
#   connections are tests/ui/test_model_picker.py's six).

from __future__ import annotations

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

# The button at the start of the top bar with who is here, and its list, opened if it is not.
HERE = """
const n = %d, b = await until(() => document.querySelector('.hdr > [data-part=np-here]'), 20000);
if (b.getAttribute('aria-expanded') !== 'true') b.click();
await until(() => document.querySelectorAll('[data-part=np-here-agent]').length === n, 20000);
await new Promise(r => setTimeout(r, 300));
const rows = [...document.querySelectorAll('[data-part=np-here-agent]')], r = b.getBoundingClientRect(), w = document.querySelector('[data-part=ws-open]').getBoundingClientRect();
return {agents: rows.map(c => c.dataset.agent), words: rows.map(c => c.innerText.replace(/\\s+/g, ' ').trim()),
  remove: rows.map(c => (x => x ? x.getAttribute('aria-label') : '')(c.querySelector('[data-part=np-here-remove]'))),
  said: b.innerText.trim(), label: b.getAttribute('aria-label'), marks: b.querySelectorAll('.np-here-mark').length,
  across: [w.left - r.right > 40, Math.abs((r.top + r.bottom) / 2 - (w.top + w.bottom) / 2) < 2],
  bar: document.querySelectorAll('#chat [data-part=np-here]').length,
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
    for gid in ("critic", "reviewer", "red-team"):
        groupchat.invite(cid, gid, available=BOTH)


# Three agents in one conversation: the button with their marks, its list of Haskap, then each agent
# with its model and Remove; a message sent while the Critic is still answering stops it
# ("Critic stopped to let you speak"), and the Critic answers the new message instead; Remove beside
# the Reviewer makes it leave with a quiet line.
@pytest.mark.parametrize("width,height", SIZES)
def test_three_agents_the_button_and_the_quiet_lines(chat, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        _three(cid)
        page.js("if (typeof npRefresh === 'function') npRefresh(); return 1")
        got = page.js(HERE % 4)
        assert got["agents"] == ["haskap", "critic", "reviewer", "red-team"], got
        assert got["words"][0].startswith("Haskap"), got
        assert got["words"][1].startswith("C Critic ") and got["words"][1].endswith("Remove"), got
        assert got["remove"][1:] == ["Remove Critic from this chat", "Remove Reviewer from this chat",
                                "Remove Red team from this chat"], got
        # At the bar's start, level with Workspace at its end; no bar over the chat.
        assert got["label"] == "In this chat: 3 agents" and got["marks"] == 3, got
        assert got["said"].endswith("3 agents" if width > 640 else "") and got["across"] == [True, True], got
        assert got["bar"] == 0 and not got["side"], got
        assert page.js("return document.getElementById('input').placeholder") == \
            "Message Haskap and the agents here, or type @ to bring one in"
        _shots(page, "in-this-chat", width)
        # Pressed again: its list closes.
        page.click("[data-part=np-here]")
        page.js("await until(() => !document.querySelector('[data-part=np-here-list]'), 5000); return 1")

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
        assert ["Critic stopped to let you speak", "np-quiet", "status"] in notices, notices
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

        # Remove beside the Reviewer: it leaves, said quietly; the others stay.
        page.js(HERE % 4)
        page.click("[data-part=np-here-agent][data-agent=reviewer] [data-part=np-here-remove]")
        notices = page.js(NOTICES % "Reviewer left · you removed it")
        assert ["Reviewer left · you removed it", "np-quiet", "status"] in notices, notices
        got = page.js(HERE % 3)
        assert got["agents"] == ["haskap", "critic", "red-team"], got
        assert got["label"] == "In this chat: 2 agents" and not got["side"], got
        _shots(page, "left-line", width)
        assert not page.errors, page.errors
    finally:
        ctl.holding.clear()
        page.close()


SUGGESTED = """
await until(() => document.querySelector('[data-part=np-suggest]'), 20000);
const c = document.querySelector('[data-part=np-suggest]');
c.scrollIntoView({block: 'center'});
return {words: c.innerText.replace(/\\s+/g, ' ').trim(), role: c.getAttribute('role'),
  invite: !!c.querySelector('[data-part=np-suggest-invite]'), side: document.documentElement.scrollWidth > innerWidth + 1}
"""


# Outside Full auto Haskap's invitation is a suggestion in the chat: its reason and Invite. Nobody
# joins until the person chooses it; then the Novelty analyst answers Haskap's reason, and the
# suggestion stays without its button.
@pytest.mark.parametrize("width,height", SIZES)
def test_haskaps_suggested_guest_comes_when_you_choose_invite(chat, tmp_path, width, height):
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    ctl = chat["ctl"]
    try:
        ctl.queue.append([("call", "propose_task", TASK),
                          ("call", "invite_guest", {"guest": "novelty", "why": "Is the claim new?"}),
                          ("text", "Proposed.")])
        _start(page, chat["world"])
        cid = page.js("const r = await post('/api/agents/planner', {request: 'Make my paper ready for ICML', connection: '"
                      + CLAUDE + "'}); location.hash = '#planner/' + r.id;"
                      " await until(async () => !(await api('/api/agents/c/' + r.id)).speaking, 30000); return r.id")
        got = page.js(SUGGESTED)
        assert got["words"] == "Haskap suggests inviting Novelty analyst Is the claim new? Invite", got
        assert got["role"] == "group" and got["invite"] and not got["side"], got
        assert _conv(cid).doc["guests"] == []
        _shots(page, "suggested", width)
        ctl.queue.append([("call", "give_verdict", {"verdict": "concerns", "summary": "Close to prior work."}),
                          ("text", "A 2025 paper did most of it.")])
        page.click("[data-part=np-suggest-invite]")
        page.js("await until(async () => { const v = await api('/api/agents/c/" + cid + "');"
                " return !v.speaking && v.messages.some(m => m.who === 'guest'); }, 30000);"
                " if (typeof npRefresh === 'function') npRefresh();"
                " await until(() => !document.querySelector('[data-part=np-suggest-invite]')"
                " && [...document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=guest]')]"
                ".some(m => /A 2025 paper/.test(m.innerText)), 20000); return 1")
        said = page.js("return [...document.querySelectorAll('[data-part=np-messages] > *')].map(x => x.innerText.replace(/\\s+/g, ' ').trim())")
        assert any("A 2025 paper did most of it." in t for t in said), said
        assert [g["id"] for g in _conv(cid).doc["guests"]] == ["novelty"]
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

    monkeypatch.setattr(call_route, "ready", lambda download=False: None)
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
