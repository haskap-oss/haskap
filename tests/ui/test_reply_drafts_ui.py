# tests/ui/test_reply_drafts_ui.py
# Purpose: A reply shown as it is written, on the real page (page/new_planner.js, the view's
#   "drafts": harness.haskap_agents.drafts): while Haskap or another agent writes, its reply
#   so far is the message it will be (its mark, name and colour, what it did on one line) in place of
#   its working line; when the reply is finished, the message takes the draft's place, where it was, and no
#   draft is left. An agent whose connection gives no partial text keeps its one-line working
#   status, then its message, as before. At 1280 wide; a screenshot of the agent's draft (HASKAP_TEST_SHOTS, group-chat).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (Haskap's and
#   the agents' sessions are the planner stand-in, tests/support/planner_standin.py, whose
#   ("write", text) step hands its turn's ``on_text`` the text so far).

from __future__ import annotations

from harness.haskap_agents import groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.ui.test_group_chat_ui import BOTH, _open, _shot, chat  # noqa: F401
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

# (A reply is on the page a moment before its turn is over: until then a message is refused.)
SAY = ("await until(async () => !(await api('/api/agents/c/' + view.id)).speaking, 15000);"
       " const r = await post('/api/agents/c/%s/say', {text: %r});"
       " if (!r.accepted) throw new Error(JSON.stringify(r));"
       " if (typeof npRefresh === 'function') npRefresh(); return 1")

HASKAP_DRAFT = """
const b = await until(() => [...document.querySelectorAll('[data-part=np-draft][data-agent=haskap]')]
  .find(x => /injected>x<\\/b>/.test(x.innerText)), 20000), d = b.querySelector('.md');
return {who: b.dataset.who, text: d.innerText.trim(), timeline: !!b.querySelector('[data-part=np-timeline]'),
  afterTimeline: !!(b.querySelector('[data-part=np-timeline]') && (b.querySelector('[data-part=np-timeline]').compareDocumentPosition(d) & Node.DOCUMENT_POSITION_FOLLOWING)),
  html: d.querySelector('script, img, b.injected') === null}
"""

GUEST_DRAFT = """
const d = await until(() => [...document.querySelectorAll('[data-part=np-messages] [data-part=np-draft][data-agent=critic]')]
  .find(x => /slow disk/.test(x.innerText)), 20000);
d.scrollIntoView({block: 'center'});
return {who: d.dataset.who, mark: d.dataset.mark, color: d.dataset.color || '', name: d.querySelector('.np-who').firstChild.textContent.trim(), timer: !!d.querySelector('.np-who [data-part=np-tl-timer]'),
  text: d.querySelector('.md').innerText.trim(), working: !!document.querySelector('[data-part=np-agent-working][data-agent=critic]'),
  gap: Math.round(d.getBoundingClientRect().top - d.previousElementSibling.getBoundingClientRect().bottom), before: d.previousElementSibling.innerText.slice(0, 40), index: [...d.parentNode.children].indexOf(d),
  side: document.documentElement.scrollWidth > innerWidth + 1}
"""

GUEST_DONE = """
const m = await until(() => [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=guest]')]
  .find(x => /stalls the export/.test(x.innerText)), 20000);
return {gap: Math.round(m.getBoundingClientRect().top - m.previousElementSibling.getBoundingClientRect().bottom), before: m.previousElementSibling.innerText.slice(0, 40), index: [...m.parentNode.children].indexOf(m),
  name: m.querySelector('.np-who').innerText.trim(), mark: m.dataset.mark, color: m.dataset.color || '',
  drafts: document.querySelectorAll('[data-part=np-draft]').length}
"""


# Haskap's reply so far as the message it will be, under what it did so far; the Critic's the same way,
# in place of its working line, then its finished message in the same place.
def test_a_reply_is_shown_as_it_is_written_then_replaced_by_the_message(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        # Haskap writes; its text so far is the message it will be, plain text under what it did.
        ctl.queue.append([("write", "Checking the export"),
                          ("write", "Checking the export path now <b class=injected>x</b>"),
                          ("tool", "mcp__haskap__propose_task"),
                          ("wait", "haskap"), ("text", "Checking the export path now: it streams.")])
        page.js(SAY % (cid, "Is the export safe on big files?"))
        got = page.js(HASKAP_DRAFT)
        assert got["who"] == "planner" and got["timeline"] and got["afterTimeline"], got
        assert got["text"] == "Checking the export path now <b class=injected>x</b>", got
        assert got["html"], got
        # While its model writes a tool call (a whole plan, no text meanwhile), its line says so, with
        # the turn's timer: never Working on nothing.
        prep = page.js("const s = await until(() => document.querySelector('[data-part=np-draft] [data-part=np-timeline] [data-part=np-tl-head]'), 20000);"
                       " s.scrollIntoView({block: 'center'}); return {text: s.innerText.replace(/\\s+/g, ' ').trim(), arcs: !!s.querySelector('[data-part=working-arcs]'), timer: !!s.querySelector('[data-part=np-tl-timer]')}")
        assert prep["text"].startswith("Writing the plan") and "action" not in prep["text"], prep
        assert prep["arcs"] and prep["timer"], prep
        _shot(page, "preparing-1280-light.png")
        ctl.gate("haskap").set()
        page.js("await until(() => [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=planner]')]"
                ".some(m => /it streams\\./.test(m.innerText)), 20000);"
                " await until(() => !document.querySelector('[data-part=np-draft]'), 20000); return 1")

        # The Critic writes: its own bubble with its mark, name and colour, not its working line.
        groupchat.invite(cid, "critic", available=BOTH)
        ctl.queue.append([("write", "One risk"), ("write", "One risk: a slow disk"),
                          ("wait", "critic"), ("text", "One risk: a slow disk stalls the export.")])
        page.js(SAY % (cid, "@critic what could fail?"))
        draft = page.js(GUEST_DRAFT)
        assert draft["who"] == "guest" and draft["mark"] == "C" and draft["name"] == "Critic", draft
        assert draft["color"] and draft["timer"], draft
        assert draft["text"] == "One risk: a slow disk" and not draft["working"], draft
        assert not draft["side"], draft
        _shot(page, "draft-1280-light.png")
        ctl.gate("critic").set()
        done = page.js(GUEST_DONE)
        assert done["drafts"] == 0, done
        assert (done["name"], done["mark"], done["color"]) == ("Critic", "C", draft["color"]), done
        # Where the draft was: the same place among the messages, right under the same one. (The
        # plan card above changes height when no one speaks any more, draft or not.)
        assert done["index"] == draft["index"] and done["before"] == draft["before"], (draft, done)
        assert abs(done["gap"] - draft["gap"]) <= 1, (draft, done)

        # An agent whose connection gives no partial text: its one-line working status, as before,
        # then its finished message; never a draft bubble.
        ctl.queue.append([("wait", "whole"), ("text", "The whole reply at once.")])
        page.js(SAY % (cid, "@critic anything else?"))
        line = page.js("const w = await until(() => document.querySelector('[data-part=np-agent-working][data-agent=critic]'), 20000);"
                       " return {text: w.innerText.replace(/\\s+/g, ' ').trim(), drafts: document.querySelectorAll('[data-part=np-draft]').length}")
        assert line["text"].startswith("C Critic") and line["drafts"] == 0, line
        ctl.gate("whole").set()
        page.js("await until(() => [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=guest]')]"
                ".some(m => /whole reply at once/.test(m.innerText)), 20000); return 1")
        assert page.js("return document.querySelectorAll('[data-part=np-draft]').length") == 0
        assert not page.errors, page.errors
    finally:
        ctl.holding.clear()
        page.close()
