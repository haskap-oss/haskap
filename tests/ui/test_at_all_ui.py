# tests/ui/test_at_all_ui.py
# Purpose: @all on the real page (page/composer.js's @ list, page/new_planner.js,
#   harness.haskap_agents.groupchat): in a chat with no other agent the @ list has no @all, and a
#   message that says it is answered by Haskap with a line under it saying no other agent is here;
#   each row has the agent's name and, on the right, what one types (@critic), and typing either finds it;
#   once agents are in the chat @all is the list's first row, "Everyone in this chat", picked with
#   the keyboard, and sent it is marked as other mentions are and every agent here answers once. At
#   1280 and 390 wide, light and dark; in Arabic the row is mirrored and in Arabic, @all as it is.
#   Screenshots of the list, the line and the answers (HASKAP_TEST_SHOTS, at-all).
# Used by: pytest browser runs; no model or provider is contacted (Haskap's and the agents' sessions
#   are the planner stand-in, as in tests/ui/test_group_chat_ui.py, whose world this is).

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import (  # noqa: F401
    BOTH,
    SIZES,
    _conv,
    _open,
    chat,
)
from tests.ui.test_model_picker import _media, pytestmark, six  # noqa: F401

SHOTS = shots_folder("at-all")

ALONE = "No other agent is in this chat yet, so only Haskap answers @all. Type @ to bring one in."

# The @ list for what is typed now: each row's name and words, whether the first is chosen, and where
# its parts are.
LIST = """
await until(() => document.querySelector('[data-part=composer-mentions][data-ui-menu=open] [role=option]'), 10000);
await new Promise(r => setTimeout(r, 300));
const rows = [...document.querySelectorAll('[data-part=composer-mentions] [role=option]')], a = rows[0];
const at = s => a.querySelector(s).getBoundingClientRect(), n = at('.cmp-mention-name'), b = at('.cmp-mention-at');
return {names: rows.map(o => o.querySelector('.cmp-mention-name').innerText), ats: rows.map(o => o.querySelector('.cmp-mention-at').innerText),
  text: document.querySelector('[data-part=composer-mentions]').innerText, by: a.querySelector('.cmp-mention-at').innerText,
  tip: a.title, chosen: rows.findIndex(o => o.getAttribute('aria-selected') === 'true'), first: n.left < b.left,
  clear: n.right <= b.left || b.right <= n.left, dir: document.documentElement.dir, side: document.documentElement.scrollWidth > innerWidth + 1}
"""

CHAT = """if (typeof npRefresh === 'function') npRefresh();
await until(() => %s, 20000);
return {rows: [...document.querySelectorAll('[data-part=np-messages] > *')].map(x => [x.dataset.part || x.dataset.who || '', x.innerText.replace(/\\s+/g, ' ').trim()]),
  marks: [...document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=person] .np-at')].map(x => x.innerText),
  roles: [...document.querySelectorAll('[data-part=np-alone]')].map(x => x.getAttribute('role')),
  side: document.documentElement.scrollWidth > innerWidth + 1}"""


# Saves the page as ``name`` in light and dark (the last ``show`` in view), when a directory for
# screenshots is named.
def _shots(page, name, show=""):
    for scheme in ("light", "dark"):
        _media(page, scheme)
        if show:
            page.js("await new Promise(r => setTimeout(r, 200)); const all = document.querySelectorAll('" + show
                    + "'); all[all.length - 1].scrollIntoView({block: 'center'}); return 1")
        if SHOTS.name:
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 200)); return 1")
            page.shot(SHOTS / f"{name}-{scheme}.png")
    _media(page, "light")


# Empties the message box and types ``text`` in it, key by key as the browser takes it.
def _type(page, text):
    page.js("const i = document.getElementById('input'); i.focus(); i.value = '';"
            " i.dispatchEvent(new Event('input', {bubbles: true})); return 1")
    page.type(text)


# Waits until the box's control sends, then presses Enter; the box is empty once it is taken.
def _send(page):
    page.js("await until(() => document.getElementById('send').dataset.mode === 'send'"
            " && !document.getElementById('send').disabled, 10000); return 1")
    page.press("Enter")
    page.js("await until(() => !document.getElementById('input').value, 15000); return 1")


# Waits until no one speaks in conversation ``cid``.
def _calm(page, cid):
    page.js("await until(async () => !(await api('/api/agents/c/" + cid + "')).speaking, 30000); return 1")


@pytest.mark.parametrize("width,height", SIZES)
def test_all_from_the_message_box(chat, tmp_path, width, height):  # noqa: F811
    page = Page(tmp_path / f"chrome-{width}", width=width, height=height)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        # No other agent here: the list has no @all; said by hand, Haskap answers and the page says why.
        _type(page, "@")
        got = page.js(LIST)
        assert "@all" not in got["names"] and "Critic" in got["names"], got
        # Beside each name what one types; who made it is not said.
        assert dict(zip(got["names"], got["ats"]))["Assumption auditor"] == "@assumptions", got
        assert got["ats"][got["names"].index("Critic")] == "@critic" and "haskap-oss" not in got["text"], got
        # Any word of the name finds it, and so does its @ name; picked, its @ name goes in.
        for typed in ("audit", "assumptions", "assumptionaud"):
            _type(page, "@" + typed)
            assert page.js(LIST)["names"] == ["Assumption auditor"], typed
        page.press("Enter")
        assert page.js("return document.getElementById('input').value") == "@assumptions "
        ctl.queue.append([("text", "It is only me here.")])
        _type(page, "@all is this plan safe?")
        _send(page)
        _calm(page, cid)
        got = page.js(CHAT % "document.querySelector('[data-part=np-alone]') && /It is only me here/.test(document.querySelector('[data-part=np-messages]').innerText)")
        i = next(k for k, r in enumerate(got["rows"]) if r[1].endswith("@all is this plan safe?"))
        assert got["rows"][i + 1] == ["np-alone", ALONE], got
        assert got["rows"][i + 2][1].endswith("It is only me here."), got
        assert got["roles"] == ["status"] and got["marks"] == ["@all"] and not got["side"], got
        assert _conv(cid).doc["guests"] == []
        _shots(page, f"alone-{width}", "[data-part=np-alone]")

        # Two agents in the chat: @all is first, chosen, and says whom it asks.
        for gid in ("critic", "reviewer"):
            groupchat.invite(cid, gid, available=BOTH)
        page.js("npRefresh(); await until(() => ((agentViews.get('" + cid + "') || {}).here || {agents: []}).agents.length === 2, 20000); return 1")
        _type(page, "@")
        got = page.js(LIST)
        assert got["names"][:2] == ["@all", "Critic"] and got["chosen"] == 0, got
        assert got["by"] == "Everyone in this chat" and got["tip"] == "Every agent in this chat answers your message", got
        assert got["first"] and got["clear"] and not got["side"], got
        _shots(page, f"list-{width}")
        # Another row and back with the arrows; what is typed narrows it; Enter picks it.
        page.press("ArrowDown")
        assert page.js(LIST)["chosen"] == 1
        page.press("ArrowUp")
        assert page.js(LIST)["chosen"] == 0
        page.type("al")
        assert page.js(LIST)["names"] == ["@all"]
        page.press("Enter")
        assert page.js("await until(() => !document.querySelector('[data-part=composer-mentions]'), 2000);"
                       " return document.getElementById('input').value") == "@all "

        # Sent: each agent here answers once, and nobody new is here.
        for _ in range(2):
            ctl.queue.append([("call", "give_verdict", {"verdict": "agree", "summary": "Fine."}),
                              ("text", "Nothing seeks the buffer.")])
        page.type("what could fail?")
        _send(page)
        page.js("await until(async () => { const v = await api('/api/agents/c/" + cid + "');"
                " return !v.speaking && v.messages.filter(m => m.who === 'guest').length === 2; }, 30000); return 1")
        got = page.js(CHAT % "document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=guest]').length === 2")
        i = next(k for k, r in enumerate(got["rows"]) if r[1].endswith("@all what could fail?"))
        answers = [r[1] for r in got["rows"][i + 1:] if r[0] == "guest"]
        assert sorted(a.split()[0] for a in answers) == ["Critic", "Reviewer"], got
        assert all(a.endswith("Nothing seeks the buffer.") for a in answers), got
        assert got["marks"] == ["@all", "@all"] and got["roles"] == ["status"] and not got["side"], got
        assert [g["id"] for g in _conv(cid).doc["guests"]] == ["critic", "reviewer"]
        _shots(page, f"answers-{width}", "[data-part=np-messages] .np-msg[data-who=guest]")
        assert not page.errors, page.errors
    finally:
        page.close()


# In Arabic: the row's words are Arabic at the row's inline end (its left), @all as it is at its start.
def test_all_in_arabic(chat, tmp_path, monkeypatch):  # noqa: F811
    from harness.runtime import language

    monkeypatch.setattr(language, "current", lambda: "ar")
    page = Page(tmp_path / "chrome-ar", width=390, height=844)
    try:
        cid = _open(page, chat)
        chat["ctl"].queue.append([("text", "أنا وحدي هنا.")])
        _type(page, "@all مرحبا")
        _send(page)
        _calm(page, cid)
        page.js(CHAT % "document.querySelector('[data-part=np-alone]')")
        # Its @ stays before it, in the message and in the line (words read right to left).
        assert page.js("""const at = (n, i) => { const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + 1); return r.getBoundingClientRect().left; };
          const m = document.querySelector('.np-msg[data-who=person] .np-at').firstChild, n = document.querySelector('[data-part=np-alone]').firstChild, i = n.data.indexOf('@all');
          return [at(m, 0) < at(m, 1), at(n, i) < at(n, i + 1)]""") == [True, True]
        _shots(page, "alone-ar", "[data-part=np-alone]")
        groupchat.invite(cid, "critic", available=BOTH)
        page.js("npRefresh(); await until(() => ((agentViews.get('" + cid + "') || {}).here || {agents: []}).agents.length === 1, 20000); return 1")
        _type(page, "@")
        got = page.js(LIST)
        assert got["dir"] == "rtl" and got["names"][0] == "@all" and got["by"] == "الجميع في هذه الدردشة", got
        assert not got["first"] and got["clear"] and not got["side"], got
        _shots(page, "list-ar")
        assert not page.errors, page.errors
    finally:
        page.close()
