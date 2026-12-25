# tests/ui/test_discussion_ui.py
# Purpose: The check-in of a long discussion between agents in Full auto, on the real
#   page (page/new_planner.js npAsk, harness.haskap_agents.groupchat._turns): an ask line, "The
#   agents are still discussing", with Let them go on and That's enough; That's enough answers it
#   and nothing more is said. At 1280 wide; a screenshot (HASKAP_TEST_SHOTS, group-chat).
# Used by: pytest browser runs, one file at a time; no model or provider is contacted (Haskap's
#   session is the planner stand-in, tests/support/planner_standin.py).

from __future__ import annotations

from harness.haskap_agents import groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.ui.test_group_chat_ui import BOTH, _open, _shot, chat  # noqa: F401
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

LINE = """if (typeof npRefresh === 'function') npRefresh();
const d = await until(() => [...document.querySelectorAll('[data-part=np-ask]')]
  .find(x => /still discussing/.test(x.innerText)), 20000);
d.scrollIntoView({block: 'center'});
return {words: d.querySelector('.np-ask-words').innerText, yes: d.querySelector('[data-part=np-ask-yes]').innerText,
  no: d.querySelector('[data-part=np-ask-no]').innerText, side: document.documentElement.scrollWidth > innerWidth + 1}
"""


def test_a_long_discussion_asks_whether_the_agents_go_on(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        groupchat.invite(cid, "reviewer", available=BOTH)
        assert groupchat._edit(cid, None, lambda c: groupchat._ask(
            c, {"kind": "discuss", "since": 0}, "The agents are still discussing"))
        got = page.js(LINE)
        assert got == {"words": "The agents are still discussing", "yes": "Let them go on",
                       "no": "That’s enough", "side": False}, got
        _shot(page, "discussion-check-in-1280-light.png")
        page.js("document.querySelector('[data-part=np-ask-no]').click();"
                " await until(() => /You said not now/.test(document.querySelector('[data-part=np-ask]').innerText), 20000);"
                " return 1")
        ask = next(m["asks"] for m in groupchat._load_conv(groupchat.Planner, cid, None).doc["messages"]
                   if m.get("asks"))
        assert ask["answer"] == "no"
        assert not page.errors, page.errors
    finally:
        page.close()


# An agent's @you stands out: a bold amber chip, the message's amber edge and "asks you" by its
# name; another agent's @name is bold. What needs you rings while the page is in use too, as its
# settings say (not in quiet hours).
def test_an_agents_at_you_stands_out_and_rings(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        assert groupchat._edit(cid, None, lambda c: c.add(
            "guest", "@reviewer, check the retries. @you, decide who approves the first watch.",
            guest="critic", name="Critic"))
        got = page.js("""if (typeof npRefresh === 'function') npRefresh();
            const m = await until(() => [...document.querySelectorAll('[data-part=np-messages] > .np-msg[data-who=guest]')]
              .find(x => x.querySelector('[data-part=np-at-you]')), 20000);
            m.scrollIntoView({block: 'center'});
            const you = m.querySelector('[data-part=np-at-you]');
            return {you: you.textContent, weight: getComputedStyle(you).fontWeight, edge: m.hasAttribute('data-asks-you'),
              label: (m.querySelector('[data-part=np-asks-you]') || {}).textContent || '',
              at: [...m.querySelectorAll('[data-part=np-at]')].map(x => x.textContent)}""")
        assert got["you"] == "@you" and int(got["weight"]) >= 700 and got["edge"], got
        assert got["label"] == " · asks you" and got["at"] == ["@reviewer"], got
        _shot(page, "at-you-1280-light.png")
        rang = page.js("let n = 0; window.notifSound = () => { n++; };"
                       " NOTIF.settings = {sound: true, quiet: {on: false}}; notifRingHere();"
                       " NOTIF.settings = {sound: false}; notifRingHere(); return n")
        assert rang == 1
        assert not page.errors, page.errors
    finally:
        page.close()


# A question an agent asked you (ask_you) is a page of the question panel above the chat box,
# tagged with its name ("Critic asks"), with its answers to choose from and your own words; two
# agents' questions are two pages of one panel; choosing an answer sends it.
def test_an_agents_question_is_a_page_of_the_question_panel(chat, tmp_path, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(groupchat, "answer_agent", lambda cid, qid, choice, words, **kw: sent.append(
        (qid, choice, words)))
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        groupchat.invite(cid, "reviewer", available=BOTH)

        def ask(c):
            c.doc["agent_questions"] = [
                {"id": "q1", "agent": "critic", "name": "Critic", "at": 1.0, "answer": None,
                 "question": "Build on your pages or replace them?",
                 "options": [{"label": "Build on them", "detail": "Keep what is there"},
                             {"label": "Replace them", "detail": ""}]},
                {"id": "q2", "agent": "reviewer", "name": "Reviewer", "at": 2.0, "answer": None,
                 "question": "Is a phone emulation enough evidence?", "options": []}]
        assert groupchat._edit(cid, None, ask)
        got = page.js("""if (typeof npRefresh === 'function') npRefresh();
            const p = await until(() => document.getElementById('np-survey'), 20000);
            return {text: p.innerText}""")
        assert "Critic asks" in got["text"] and "Build on your pages or replace them?" in got["text"], got
        assert "1 of 2" in got["text"] and "Build on them" in got["text"], got
        _shot(page, "agent-question-1280-light.png")
        page.js("[...document.querySelectorAll('#np-survey button')].find(b => /Build on them/.test(b.innerText)).click();"
                " await until(() => /Reviewer asks/.test(document.getElementById('np-survey').innerText), 20000); return 1")
        page.js("await new Promise(r => setTimeout(r, 400)); return 1")
        assert sent == [("q1", 0, "")]
        assert not page.errors, page.errors
    finally:
        page.close()
