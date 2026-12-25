# tests/ui/test_reply_drafts_ui.py
# Purpose: A reply shown as it is written, on the real page (page/new_planner.js, the view's
#   "drafts": harness.haskap_agents.drafts): while Haskap writes, its text so far is in its Working
#   bubble under the step timeline; while an agent writes, its reply so far is its own bubble (its
#   mark, name and colour, as its finished message is drawn) in place of its one-line working
#   status; when the reply is finished, the message takes the draft's place, where it was, and no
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

SAY = ("const r = await post('/api/agents/c/%s/say', {text: %r});"
       " if (!r.accepted) throw new Error(JSON.stringify(r));"
       " if (typeof npRefresh === 'function') npRefresh(); return 1")

HASKAP_DRAFT = """
const d = await until(() => [...document.querySelectorAll('[data-part=np-turn] [data-part=np-draft]')]
  .find(x => /injected>x<\\/b>/.test(x.innerText)), 20000);
const b = d.closest('[data-part=np-turn]');
return {who: b.dataset.who, text: d.innerText.trim(), timeline: !!b.querySelector('[data-part=np-timeline]'),
  afterTimeline: !!(b.querySelector('[data-part=np-timeline]') && (b.querySelector('[data-part=np-timeline]').compareDocumentPosition(d) & Node.DOCUMENT_POSITION_FOLLOWING)),
  html: d.querySelector('script, img, b.injected') === null}
"""

GUEST_DRAFT = """
const d = await until(() => [...document.querySelectorAll('[data-part=np-messages] [data-part=np-draft][data-agent=critic]')]
  .find(x => /slow disk/.test(x.innerText)), 20000);
d.scrollIntoView({block: 'center'});
return {who: d.dataset.who, mark: d.dataset.mark, color: d.dataset.color || '', name: d.querySelector('.np-who').innerText.trim(),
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


# Haskap's reply so far in its Working bubble, under its timeline; the Critic's reply so far as its
# own bubble, in place of its working line, then its finished message in the same place.
def test_a_reply_is_shown_as_it_is_written_then_replaced_by_the_message(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        # Haskap writes; its text so far is in its Working bubble, plain text under the timeline.
        ctl.queue.append([("write", "Checking the export"),
                          ("write", "Checking the export path now <b class=injected>x</b>"),
                          ("tool", "mcp__haskap__propose_task"),
                          ("wait", "haskap"), ("text", "Checking the export path now: it streams.")])
        page.js(SAY % (cid, "Is the export safe on big files?"))
        got = page.js(HASKAP_DRAFT)
        assert got["who"] == "planner" and got["timeline"] and got["afterTimeline"], got
        assert got["text"] == "Checking the export path now <b class=injected>x</b>", got
        assert got["html"], got
        # While its model writes a tool call (a whole plan, no text meanwhile), the call is a
        # running step of its turn, with its timer: never Working on nothing.
        prep = page.js("const s = await until(() => document.querySelector('[data-part=np-turn] [data-part=np-step][data-preparing]'), 20000);"
                       " return {text: s.innerText.replace(/\\s+/g, ' ').trim(), state: s.dataset.state,"
                       " head: s.closest('[data-part=np-timeline]').querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim()}")
        assert prep["state"] == "running" and prep["text"].startswith("Writing the plan"), prep
        assert "action" not in prep["head"], prep
        page.js("document.querySelector('[data-part=np-step][data-preparing]').scrollIntoView({block: 'center'}); return 1")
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
        assert draft["color"], draft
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
