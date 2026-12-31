# tests/ui/test_reply_drafts_ui.py
# Purpose: A reply shown as it is written, on the real page (page/new_planner.js, the view's
#   "drafts": harness.haskap_agents.drafts): while Haskap or another agent writes, its reply
#   so far is the message it will be (its mark, name and colour, what it did on one line) in place of
#   its working line; when the reply is finished, the message takes the draft's place, where it was, and no
#   draft is left. An agent whose connection gives no partial text keeps its one-line working
#   status, then its message, as before. Meanwhile the rest of the chat is not drawn again. At 1280 wide; a screenshot of the agent's draft (HASKAP_TEST_SHOTS, group-chat).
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


# While Haskap works and writes, only that is drawn: the messages above stay the very same nodes, the
# turn's timer moves, and what the page has of the conversation is what the server says it is.
def test_what_is_said_already_is_not_drawn_again_while_a_reply_is_written(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    ctl = chat["ctl"]
    try:
        cid = _open(page, chat)
        ctl.queue.append([("tool", "mcp__haskap__list_entries"), ("wait", "started"), ("write", "It is"),
                          ("wait", "wrote"), ("write", "It is the disk, "), ("tool", "mcp__haskap__list_entries"),
                          ("write", "It is the disk, I think"), ("wait", "haskap"),
                          ("text", "It is the disk, I think. Move it.")])
        page.js(SAY % (cid, "Why does it stop?"))
        page.js("""await until(() => document.querySelector('[data-part=np-agent-working]'), 20000);
          await until(() => [...document.querySelectorAll('.np-msg[data-who=person]')].some(m => /Why does it stop/.test(m.innerText)), 9000);
          await new Promise(r => setTimeout(r, 2500));
          window.kept = [...document.querySelectorAll('[data-part=np-messages] > .np-msg')];
          window.timer = document.querySelector('[data-part=np-agent-working] [data-part=np-tl-timer]').textContent; return 1""")
        # Nothing but the time changes: the line is the same one, its timer moves. (The server makes its answer anew every
        # half minute at the latest, whatever changed: looked at again when that fell in between.)
        for _ in range(3):
            still = page.js("""const line = document.querySelector('[data-part=np-agent-working]'), path = '/api/agents/c/%s';
          const a = await api(path); await new Promise(r => setTimeout(r, 4500)); const b = await api(path);
          return {line: line.isConnected, same: a === b, timer: line.querySelector('[data-part=np-tl-timer]').textContent !== window.timer}""".replace("%s", cid))
            if still["same"]:
                break
        assert still == {"line": True, "same": True, "timer": True}, still
        for gate, words in (("started", "It is"), ("wrote", "It is the disk, I think")):
            ctl.gate(gate).set()
            got = page.js("""const words = %r; await until(() => { const d = document.querySelector('[data-part=np-draft] > .md'); return d && d.innerText.trim() === words; }, 20000);
              const plain = await (await fetch('/api/agents/c/%s', {headers: {'X-Haskap-Session': localStorage.getItem('haskap_session')}})).json(), mine = await api('/api/agents/c/%s');
              const said = v => JSON.stringify(v, (k, x) => k === 'now' ? undefined : x);
              return {kept: window.kept.length > 1 && window.kept.every(n => n.isConnected), agree: said(plain) === said(mine),
                drafts: document.querySelectorAll('[data-part=np-draft]').length, lines: document.querySelectorAll('[data-part=np-agent-working]').length}""".replace("%r", repr(words)).replace("%s", cid))
            assert got == {"kept": True, "agree": True, "drafts": 1, "lines": 0}, got
        ctl.gate("haskap").set()
        done = page.js("""await until(() => [...document.querySelectorAll('.np-msg[data-who=planner]')].some(m => /Move it[.]/.test(m.innerText)), 20000);
          return {drafts: document.querySelectorAll('[data-part=np-draft]').length, lines: document.querySelectorAll('[data-part=np-agent-working]').length,
            asked: document.querySelectorAll('.np-msg[data-who=person]').length}""")
        assert done == {"drafts": 0, "lines": 0, "asked": 2}, done
        assert not page.errors, page.errors
    finally:
        ctl.holding.clear()
        page.close()


# Holds the words of a bubble as they come (npDraftHold) and compares where everything in it is with a
# bubble of the same words that is not held; and that the page's words are laid out alone while they are.
HOLD = r"""const text = '## A heading\n\nThe export stops on **big files** because `the disk` is slow, so this line goes on until it is longer than one line of the bubble can be.\n\n- one\n- two that is long enough to need a second line in this bubble, as a list item of a real answer often is\n\n```\npython run.py --all --with-a-very-long-line-that-does-not-fit-in-the-bubble-and-so-scrolls-inside-its-own-box-as-code-does\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n> quoted\n\n1. last\n';
  const msgs = document.querySelector('[data-part=np-messages]'), off = [];
  const make = () => { const d = npMessage({who: 'planner', name: '', text: 'x'}); d.dataset.part = 'np-draft'; msgs.append(d); return d; };
  const at = d => { const o = d.getBoundingClientRect(), out = [o.width, o.height]; const say = r => out.push(r.left - o.left, r.top - o.top, r.width, r.height);
    for (const e of d.querySelectorAll('.md *')) say(e.getBoundingClientRect()); const r = document.createRange(); r.selectNodeContents(d.querySelector('.md')); for (const q of r.getClientRects()) say(q); return out; };
  let kept = 0, n = 0;
  for (const wide of ['', '320px']) { msgs.style.width = wide;
    for (const from of [0, 14, 160, 270, 430]) { const a = make(), b = make(), held = a.querySelector('.md'), free = b.querySelector('.md');
      for (let i = from + 1; i <= text.length; i += 3) { for (const m of [held, free]) m.replaceChildren(...md(text.slice(from, i)).childNodes);
        const was = held.style.height; npDraftHold(held, true); n++; if (was && was === held.style.height) kept++;
        const x = at(a), y = at(b); if (x.length !== y.length || x.some((v, k) => Math.abs(v - y[k]) > 0.6)) off.push([wide, from, i, x.slice(0, 2), y.slice(0, 2), x.findIndex((v, k) => Math.abs(v - y[k]) > 0.6)]); }
      npDraftHold(held, false); if (held.style.height || held.classList.contains('np-draft-held') || Math.abs(a.offsetHeight - b.offsetHeight) > 0.6) off.push('let go');
      a.remove(); b.remove(); } }
  msgs.style.width = ''; return {off: off.slice(0, 5), many: off.length, n, kept}"""


def test_words_held_while_they_flow_look_as_they_would(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        _open(page, chat)
        got = page.js(HOLD)
        assert not got["off"] and got["kept"] > got["n"] / 2, got
        assert not page.errors, page.errors
    finally:
        page.close()
