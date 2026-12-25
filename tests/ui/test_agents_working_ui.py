# tests/ui/test_agents_working_ui.py
# Purpose: Checks how agents that work are drawn in the chat, in a real Chrome (page/new_planner.js
#   npWorkLine, npDraftBubble, npTimeline): Haskap and any other agent alike, one line each (mark, name, arcs,
#   what it does now, timer) that opens to its steps, its latest few under it while it works alone, and
#   once done one line on its message ("Worked for 34 s · 9 actions").
# Used by: pytest browser runs. The turns are recorded as the product records them (harness.haskap_agents.
#   activity, drafts) with no model behind them; nothing is contacted. HASKAP_TEST_SHOTS names a
#   directory for screenshots (its "agents-working" folder).

from __future__ import annotations

import pytest

from harness.haskap_agents import activity, drafts, groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import BOTH, _conv, _media, _open, chat  # noqa: F401
from tests.ui.test_model_picker import pytestmark, six  # noqa: F401

SHOTS = shots_folder("agents-working")
NAMES = {"haskap": "Haskap", "critic": "Critic", "red-team": "Red team", "reviewer": "Reviewer",
         "assumptions": "Assumption auditor", "novelty": "Novelty analyst"}
# What each does in these tests: (tool, arguments, what came back), the last one still running.
STEPS = [("read_page", {"url": "https://docs.python.org/3/library/io.html"}, "The page"),
         ("web_search", {"query": "stream a large CSV export"}, "6 results"),
         ("workspace_read", {"path": "src/export.py"}, "src/export.py: 120 lines"),
         ("workspace_search", {"text": "open("}, "4 matching lines"),
         ("workspace_read", {"path": "src/store.py"}, "src/store.py: 80 lines")]

LINES = """return [...document.querySelectorAll('[data-part=np-agent-working]')].map(l => {
  const b = l.querySelector('[data-part=np-work-line]'), said = b.querySelector('.np-line');
  return {who: l.dataset.agent, state: l.dataset.state, tag: b.tagName, open: b.getAttribute('aria-expanded'), kinds: [...b.children].map(k => (k.getAttribute('class') || k.tagName).split(' ')[0]),
    said: said.innerText.replace(/\\s+/g, ' ').trim(), timer: b.querySelector('[data-part=np-tl-timer]').innerText, x: Math.round(b.getBoundingClientRect().left), h: b.offsetHeight,
    name: Math.round(b.querySelector('b').getBoundingClientRect().left), recent: [...l.querySelectorAll('[data-part=np-work-recent] > li')].map(s => s.innerText.replace(/\\s+/g, ' ').trim()),
    rail: l.querySelectorAll('[data-part=np-rail] > li').length, helpers: l.querySelectorAll('[data-part=np-helper]').length}; })"""


# One agent at work in conversation cid: a turn as the product records it, with `done` steps finished and
# (unless running is False) one running.
class Work:
    def __init__(self, cid: str, who: str, done: int = 0, running: bool = True):
        self.cid, self.who = cid, who
        self.turn = activity.begin_turn(cid, None, who, NAMES[who])
        self.rec = activity.Recorder(cid, None, who, NAMES[who])
        self.now = None
        for k in range(done):
            self.step(k, end=True)
        if running:
            self.step(done)

    # Starts its k-th step (and ends it when end).
    def step(self, k: int, end: bool = False) -> None:
        self.finish()
        tool, args, came = STEPS[k % len(STEPS)]
        self.now = self.rec.start(tool, args)
        self.came = came
        if end:
            self.finish()

    def finish(self) -> None:
        if self.now is not None:
            self.rec.finish(self.now, self.came, False)
            self.now = None

    # Its turn is over, with the message it wrote.
    def end(self, text: str) -> None:
        self.finish()
        conv = _conv(self.cid)
        own = {} if self.who == "haskap" else {"guest": self.who, "name": NAMES[self.who]}
        conv.add("planner" if self.who == "haskap" else "guest", text, turn=self.turn["id"], **own)
        conv.save()
        activity.end_turn(self.cid, None, self.turn, "done")


# Ends every turn and draft a test left running, so the next starts with none.
@pytest.fixture(autouse=True)
def _nothing_left_running():
    yield
    with activity._MU:
        activity._TURNS.clear()
        activity._WAITING.clear()
    with drafts._MU:
        drafts._DRAFTS.clear()


# The page reads the conversation again and waits until js holds.
def _see(page, js: str) -> None:
    page.js("npRefresh(); await until(() => " + js + ", 15000); await new Promise(r => setTimeout(r, 250)); return 1", timeout=40)


# A picture of the chat's end, the plan's card put away.
def shot(page, name: str, scheme: str = "light") -> None:
    if not SHOTS.name:
        return
    _media(page, scheme)
    page.js("""const s = document.createElement('style'); s.id = 'no-plan'; s.textContent = '.plan-card{display:none!important}'; document.head.append(s);
        document.getElementById('chat').scrollTop = 1e6; await document.fonts.ready; await new Promise(r => setTimeout(r, 300)); return 1""")
    page.shot(SHOTS / f"{name}.png")
    page.js("document.getElementById('no-plan').remove(); return 1")
    _media(page, "light")


# Haskap, then the Critic, each working alone with the same five steps: the very same line in the same
# place, its latest three finished steps under it, pressed all of them, and the same one line on its
# message once done.
def test_haskap_and_any_other_agent_work_the_same(chat, tmp_path):  # noqa: F811
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        cid = _open(page, chat)
        groupchat.invite(cid, "critic", available=BOTH)
        seen, opened, done = {}, {}, {}
        for who in ("haskap", "critic"):
            work = Work(cid, who, done=5)
            _see(page, f"document.querySelector('[data-part=np-agent-working][data-agent={who}] [data-part=np-work-recent]')")
            seen[who] = page.js(LINES)
            shot(page, f"one-working-{who}")
            if who == "critic":
                shot(page, "one-working-critic-dark", "dark")
            page.js("document.querySelector('[data-part=np-work-line]').click(); return 1")
            # (A redraw keeps it open, and the focus on it.)
            page.js("document.querySelector('[data-part=np-work-line]').focus(); return 1")
            work.step(1)
            _see(page, "/Searching the web/.test(document.querySelector('[data-part=np-work-line]').innerText)")
            opened[who] = [*page.js(LINES), page.js("return document.activeElement.dataset.part || ''")]
            shot(page, f"one-working-{who}-opened")
            page.js("document.querySelector('[data-part=np-work-line]').click(); return 1")
            work.end("It opens the file for every row. **Stream it** instead.")
            _see(page, "!document.querySelector('[data-part=np-agent-working]')")
            done[who] = page.js("""const h = [...document.querySelectorAll('[data-part=np-tl-head]')].pop(), m = h.closest('.np-msg');
                return {head: h.innerText.replace(/\\s+/g, ' ').replace(/for [^·]*/, 'for ').trim(), at: Math.round(h.getBoundingClientRect().left), open: h.getAttribute('aria-expanded'),
                  first: m.children[1] === h.parentNode, msg: Math.round(m.getBoundingClientRect().left)}""")
        assert not page.errors, page.errors
    finally:
        page.close()
    (h,), (c,) = seen["haskap"], seen["critic"]
    same = ("state", "tag", "open", "kinds", "said", "x", "h", "name", "recent", "rail")
    assert {k: h[k] for k in same} == {k: c[k] for k in same}, (h, c)
    assert (h["who"], c["who"]) == ("haskap", "critic") and h["tag"] == "BUTTON" and h["open"] == "false", h
    assert h["said"].startswith("Reading") and len(h["recent"]) == 3, h
    assert [r.split()[0] for r in h["recent"]] == ["Read", "Searched", "Read"], h
    # Its name stands where the message's words will.
    assert abs(h["name"] - done["haskap"]["msg"]) <= 1, (h, done)
    for who in ("haskap", "critic"):
        assert opened[who][0]["open"] == "true" and opened[who][0]["rail"] == 7 and opened[who][1] == "np-work-line", opened[who]
        assert done[who]["head"] == "Worked for · 7 actions" and done[who]["open"] == "false" and done[who]["first"], done
    assert {**done["haskap"]} == {**done["critic"]}, done
